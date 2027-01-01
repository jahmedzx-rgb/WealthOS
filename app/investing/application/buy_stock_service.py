from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.investment_account_resolver import (
    InvestmentAccountResolver,
)
from app.accounting.services.ledger_service import LedgerService
from app.investing.enums.trade_type import TradeType
from app.investing.enums.option_position_effect import (
    option_position_effect_label,
    resolve_option_position_effect,
)
from app.investing.repositories.security_repository import (
    SecurityRepository,
)
from app.investing.repositories.trade_repository import TradeRepository
from app.investing.services.position_service import PositionService
from app.investing.models.portfolio import Portfolio
from app.core.balance_policy import has_insufficient_balance
from app.investing.services.option_contract import contract_multiplier, option_contract_details
from app.investing.services.option_collateral import cash_secured_put_collateral


class BuyStockService:
    def __init__(self, db: Session, user_id: int = 1):
        self.db = db
        self.trade_repository = TradeRepository(db)
        self.position_service = PositionService(db)
        self.security_repository = SecurityRepository(db)
        self.ledger = LedgerService(db)
        self.user_id = user_id
        self.investment_account_resolver = (
            InvestmentAccountResolver(db)
        )

    def buy(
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
        expired_short_option: bool = False,
    ):
        security = self.security_repository.get(
            security_id,
        )

        if security is None:
            raise ValueError(
                f"Security with id {security_id} not found."
            )

        portfolio = self.db.query(Portfolio).filter(Portfolio.id == portfolio_id).with_for_update().one()
        if security.currency_code != portfolio.base_currency.code:
            raise ValueError(
                f"{security.name} trades in {security.currency_code} and cannot be added to a {portfolio.base_currency.code} portfolio. Select a compatible portfolio."
            )

        position_before_trade = self.position_service.get_position(
            portfolio_id=portfolio_id,
            security_id=security_id,
        )
        position_effect = (
            resolve_option_position_effect(
                TradeType.BUY,
                position_before_trade["quantity"],
            )
            if security.security_type == "OPTION"
            else None
        )
        if expired_short_option and (
            position_before_trade["quantity"] >= 0 or security.security_type != "OPTION"
            or price != 0 or commission != 0 or quantity <= 0
        ):
            raise ValueError("An expiration requires an open short option and zero settlement cost.")
        recorded_effect = position_effect.value if position_effect else None
        action = option_position_effect_label(position_effect) if position_effect else "Buy"
        if expired_short_option:
            recorded_effect = "EXPIRED"
            action = "Option expired"

        trade = self.trade_repository.create_trade(
            portfolio_id=portfolio_id,
            broker_id=broker_id,
            security_id=security_id,
            side=TradeType.BUY,
            position_effect=recorded_effect,
            quantity=quantity,
            price=price,
            commission=commission,
            trade_date=trade_date,
        )

        multiplier = contract_multiplier(security.security_type)
        current_position = self.position_service.get_position(portfolio_id, security_id)
        closing_short_option = (
            security.security_type == "OPTION"
            and current_position["quantity"] < Decimal("0")
        )
        gross_cost = quantity * price * multiplier
        total_cost = gross_cost + commission

        reserved_after_trade = cash_secured_put_collateral(self.db, portfolio_id)
        if closing_short_option:
            contract = option_contract_details(security.symbol)
            if contract is not None and contract[1] == "PUT":
                released_collateral = quantity * contract[2] * multiplier
                reserved_after_trade = max(Decimal("0"), reserved_after_trade - released_collateral)
        available_cash = portfolio.cash_balance - reserved_after_trade

        if not expired_short_option and has_insufficient_balance(available_cash, total_cost):
            raise ValueError(
                f"Insufficient portfolio cash. Available after option collateral: {available_cash:.2f}; "
                f"required: {total_cost:.2f}. Fund the portfolio before buying."
            )
        portfolio.cash_balance -= total_cost

        if closing_short_option:
            if quantity > abs(current_position["quantity"]):
                raise ValueError("Buy quantity exceeds the open short option contracts.")
            opening_premium = quantity * current_position["average_cost"] * multiplier
            position = self.position_service.close_short_option(
                portfolio_id=portfolio_id,
                security_id=security_id,
                quantity=quantity,
            )
        else:
            opening_premium = Decimal("0")
            position = self.position_service.update_buy(
                portfolio_id=portfolio_id,
                security_id=security_id,
                quantity=quantity,
                price=price,
            )

        investment_account = (
            self.investment_account_resolver.resolve(
                security,
            )
        )

        cash_account = (
            self.investment_account_resolver
            .get_brokerage_cash_account()
        )
        fee_account = self.investment_account_resolver.account_resolver.get_by_code(5610)
        gain_account = self.investment_account_resolver.account_resolver.get_realized_gain_account()
        loss_account = self.investment_account_resolver.account_resolver.get_realized_loss_account()

        display_name = security.name.removesuffix(" Fund") if security.security_type == "REIT" else security.name
        if closing_short_option:
            realized_gain_loss = opening_premium - gross_cost
            lines = [
                JournalLineInput(account_id=investment_account.id, debit=opening_premium, credit=Decimal("0.00")),
                *([JournalLineInput(account_id=fee_account.id, debit=commission, credit=Decimal("0.00"))] if commission else []),
                *([JournalLineInput(account_id=cash_account.id, credit=total_cost)] if total_cost else []),
            ]
            if realized_gain_loss > 0:
                lines.append(JournalLineInput(account_id=gain_account.id, debit=Decimal("0.00"), credit=realized_gain_loss))
            elif realized_gain_loss < 0:
                lines.append(JournalLineInput(account_id=loss_account.id, debit=-realized_gain_loss, credit=Decimal("0.00")))
        else:
            lines = [
                JournalLineInput(account_id=investment_account.id, debit=gross_cost, credit=Decimal("0.00")),
                *([JournalLineInput(account_id=fee_account.id, debit=commission, credit=Decimal("0.00"))] if commission else []),
                JournalLineInput(account_id=cash_account.id, debit=Decimal("0.00"), credit=total_cost),
            ]
        entry = self.ledger.post(
            user_id=self.user_id,
            description=f"{action} · {display_name} · {format(quantity.normalize(), 'f')} Units",
            transaction_date=trade_date,
            lines=lines,
            related_reference=f"portfolio:{portfolio_id}:security:{security_id}",
        )

        if auto_commit:
            self.db.commit()
            self.db.refresh(trade)
            self.db.refresh(position)
            self.db.refresh(entry)

        return {
            "trade": trade,
            "position": position,
            "journal_entry": entry,
        }
