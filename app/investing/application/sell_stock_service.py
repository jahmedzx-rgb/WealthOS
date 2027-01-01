from datetime import datetime
from decimal import Decimal

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.investment_account_resolver import InvestmentAccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.investing.enums.trade_type import TradeType
from app.investing.enums.option_position_effect import (
    option_position_effect_label,
    resolve_option_position_effect,
)
from app.investing.repositories.trade_repository import TradeRepository
from app.investing.services.position_service import PositionService
from app.investing.services.sale_calculation_service import (
    SaleCalculationService,
)
from app.investing.models.portfolio import Portfolio
from app.investing.repositories.security_repository import SecurityRepository
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.models.trade import Trade
from app.investing.services.option_contract import contract_multiplier, option_contract_details
from app.investing.services.option_collateral import cash_secured_put_collateral


class SellStockService:
    def __init__(self, db: Session, user_id: int = 1):
        self.db = db
        self.trade_repository = TradeRepository(db)
        self.position_service = PositionService(db)
        self.sale_calculation = SaleCalculationService()
        self.ledger = LedgerService(db)
        self.user_id = user_id
        self.security_repository = SecurityRepository(db)
        self.investment_account_resolver = InvestmentAccountResolver(db)

    def sell(
        self,
        portfolio_id: int,
        broker_id: int,
        security_id: int,
        quantity: Decimal,
        price: Decimal,
        commission: Decimal,
        trade_date: datetime,
        *,
        auto_commit: bool = True,
    ):
        portfolio = self.db.query(Portfolio).filter(Portfolio.id == portfolio_id).with_for_update().one()
        security = self.security_repository.get(security_id)
        if security is None:
            raise ValueError(f"Security with id {security_id} not found.")
        if security.currency_code != portfolio.base_currency.code:
            raise ValueError(
                f"{security.name} trades in {security.currency_code} and cannot be sold through a {portfolio.base_currency.code} portfolio. Select its original compatible portfolio."
            )

        current_position = self.position_service.get_position(portfolio_id, security_id)
        opening_short_option = (
            security.security_type == "OPTION"
            and current_position["quantity"] <= Decimal("0")
        )
        position_effect = (
            resolve_option_position_effect(TradeType.SELL, current_position["quantity"])
            if security.security_type == "OPTION"
            else None
        )
        multiplier = contract_multiplier(security.security_type)

        if opening_short_option:
            contract = option_contract_details(security.symbol)
            if contract is None:
                raise ValueError("The option symbol must include its type and strike price.")
            total_short_contracts = abs(current_position["quantity"]) + quantity
            gross_proceeds = quantity * price * multiplier
            net_proceeds = gross_proceeds - commission
            if contract[1] == "CALL":
                underlying_symbol = contract[0]
                underlying = self.db.query(Security).filter(
                    func.upper(Security.symbol) == underlying_symbol.upper()
                ).first()
                underlying_position = None if underlying is None else self.db.query(Position).filter(
                    Position.portfolio_id == portfolio_id,
                    Position.security_id == underlying.id,
                ).first()
                required_shares = total_short_contracts * multiplier
                owned_shares = Decimal("0") if underlying_position is None else underlying_position.quantity
                # The live position includes trades posted after a historical
                # contract. Reconstruct the underlying balance at the option's
                # trade date so a later stock sale does not block backfilling a
                # valid covered call.
                if underlying is not None:
                    later_trades = self.db.query(Trade).filter(
                        Trade.portfolio_id == portfolio_id,
                        Trade.security_id == underlying.id,
                        Trade.trade_date > trade_date,
                    ).all()
                    later_effect = sum(
                        (
                            item.quantity
                            if item.side == TradeType.BUY
                            else -item.quantity
                        )
                        for item in later_trades
                    )
                    owned_shares -= later_effect
                if owned_shares < required_shares:
                    raise ValueError(
                        f"Covered call requires {required_shares.normalize()} {underlying_symbol} shares; "
                        f"the portfolio owns {owned_shares.normalize()}."
                    )
            else:
                other_put_collateral = cash_secured_put_collateral(
                    self.db,
                    portfolio_id,
                    exclude_security_id=security_id,
                )
                required_put_collateral = total_short_contracts * contract[2] * multiplier
                total_collateral = other_put_collateral + required_put_collateral
                projected_cash = portfolio.cash_balance + net_proceeds
                if projected_cash < total_collateral:
                    raise ValueError(
                        "Cash-secured put requires "
                        f"{total_collateral:.2f} reserved cash after the trade; "
                        f"the portfolio would hold {projected_cash:.2f}."
                    )
            sale = {
                "cost_basis": Decimal("0"),
                "gross_proceeds": gross_proceeds,
                "net_proceeds": net_proceeds,
                "realized_gain_loss": Decimal("0"),
            }
            position = self.position_service.update_short_option(
                portfolio_id=portfolio_id,
                security_id=security_id,
                quantity=quantity,
                price=price,
            )
        else:
            position = self.position_service.validate_sell(
                portfolio_id=portfolio_id,
                security_id=security_id,
                quantity=quantity,
            )
            sale = self.sale_calculation.calculate(
                average_cost=position.average_cost,
                sell_quantity=quantity,
                sell_price=price,
                commission=commission,
                multiplier=multiplier,
            )
            self.position_service.update_sell(
                portfolio_id=portfolio_id,
                security_id=security_id,
                quantity=quantity,
            )

        portfolio.cash_balance += sale["net_proceeds"]

        trade = self.trade_repository.create_trade(
            portfolio_id=portfolio_id,
            broker_id=broker_id,
            security_id=security_id,
            side=TradeType.SELL,
            position_effect=position_effect.value if position_effect else None,
            quantity=quantity,
            price=price,
            commission=commission,
            trade_date=trade_date,
        )

        investment_account = self.investment_account_resolver.resolve(security)

        cash_account = (
            self.investment_account_resolver.get_brokerage_cash_account()
        )
        gain_account = self.investment_account_resolver.account_resolver.get_realized_gain_account()
        loss_account = self.investment_account_resolver.account_resolver.get_realized_loss_account()
        fee_account = self.investment_account_resolver.account_resolver.get_by_code(5610)

        display_name = security.name.removesuffix(" Fund") if security.security_type == "REIT" else security.name
        gross_gain_loss = sale["gross_proceeds"] - sale["cost_basis"]
        lines = [JournalLineInput(account_id=cash_account.id, debit=sale["net_proceeds"], credit=Decimal("0.00"))]
        if opening_short_option:
            lines.append(JournalLineInput(
                account_id=investment_account.id,
                debit=Decimal("0.00"),
                credit=sale["gross_proceeds"],
            ))
        else:
            lines.append(JournalLineInput(
                account_id=investment_account.id,
                debit=Decimal("0.00"),
                credit=sale["cost_basis"],
            ))
        if commission:
            lines.append(JournalLineInput(account_id=fee_account.id, debit=commission, credit=Decimal("0.00")))
        if not opening_short_option and gross_gain_loss > 0:
            lines.append(JournalLineInput(account_id=gain_account.id, debit=Decimal("0.00"), credit=gross_gain_loss))
        elif not opening_short_option and gross_gain_loss < 0:
            lines.append(JournalLineInput(account_id=loss_account.id, debit=-gross_gain_loss, credit=Decimal("0.00")))
        action_label = option_position_effect_label(position_effect) if position_effect else "Sell"
        entry = self.ledger.post(
            user_id=self.user_id,
            description=f"{action_label} · {display_name} · {format(quantity.normalize(), 'f')} Units",
            transaction_date=trade_date,
            lines=lines,
            related_reference=f"portfolio:{portfolio_id}:security:{security_id}",
        )

        if auto_commit:
            self.db.commit()
            self.db.refresh(trade)
            self.db.refresh(entry)

        return {
            "trade": trade,
            "sale": sale,
            "journal_entry": entry,
        }
