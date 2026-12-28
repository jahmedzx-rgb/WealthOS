from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.accounting.models.journal_entry import JournalEntry
from app.accounting.models.journal_line import JournalLine
from app.accounting.schemas.journal import JournalLineInput
from app.accounting.services.account_resolver import AccountResolver
from app.accounting.services.ledger_service import LedgerService
from app.core.models.entity import Entity
from app.core.models.user import User
from app.core.settings import settings
from app.investing.models.broker import Broker
from app.investing.models.distribution_announcement import DistributionAnnouncement
from app.investing.models.portfolio import Portfolio
from app.investing.models.position import Position
from app.investing.models.security import Security
from app.investing.models.trade import Trade
from app.investing.services.distribution_provider import (
    MultiSourceDistributionProvider,
    VerifiedFundDistributionProvider,
    VerifiedSaudiExchangeDistributionProvider,
    YahooDistributionProvider,
)


CENT = Decimal("0.01")
CONFIRMED_RECEIPT_SOURCE = "Owner-confirmed broker receipt"


class DistributionTrackingService:
    def __init__(self, db: Session, user_id: int):
        self.db = db
        self.user_id = user_id

    def _eligible_quantity(self, position: Position, eligibility_date: date) -> Decimal:
        # Reconstruct the record-date holding from the current position by
        # reversing only trades that happened after that date. Summing trade
        # history loses opening-balance units whenever a later trade exists.
        later_trades = self.db.query(Trade).filter(
            Trade.portfolio_id == position.portfolio_id,
            Trade.security_id == position.security_id,
            Trade.trade_date >= datetime.combine(eligibility_date + timedelta(days=1), time.min),
        ).all()
        return self._quantity_before_later_trades(Decimal(position.quantity), later_trades)

    @staticmethod
    def _quantity_before_later_trades(current_quantity: Decimal, later_trades: list[Trade]) -> Decimal:
        quantity = current_quantity
        for trade in later_trades:
            quantity += -Decimal(trade.quantity) if trade.side.upper() == "BUY" else Decimal(trade.quantity)
        return quantity

    @staticmethod
    def _distribution_amounts(quantity: Decimal, amount_per_unit: Decimal,
                              tax_rate: Decimal) -> tuple[Decimal, Decimal, Decimal]:
        gross = (quantity * amount_per_unit).quantize(CENT, rounding=ROUND_HALF_UP)
        tax = (gross * tax_rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        return gross, tax, gross - tax

    def _refresh_known_announcement_amounts(self) -> int:
        """Recalculate every stored stock/fund distribution from its record-date holding.

        This is intentionally independent of the current provider response so an
        older announcement is repaired even after it disappears from a market
        feed. The tax rate recorded on the event is retained as its audit rule.
        """
        rows = (self.db.query(DistributionAnnouncement, Position)
            .join(Position,
                  (Position.portfolio_id == DistributionAnnouncement.portfolio_id)
                  & (Position.security_id == DistributionAnnouncement.security_id))
            .join(Portfolio, Portfolio.id == DistributionAnnouncement.portfolio_id)
            .filter(
                DistributionAnnouncement.user_id == self.user_id,
                or_(Portfolio.verified_distributions_only.is_(False),
                    DistributionAnnouncement.source.contains(CONFIRMED_RECEIPT_SOURCE)),
            )
            .all())
        recalculated = 0
        for item, position in rows:
            confirmed = CONFIRMED_RECEIPT_SOURCE in item.source
            quantity = (Decimal(item.eligible_quantity) if confirmed
                        else max(Decimal("0"), self._eligible_quantity(position, item.eligibility_date)))
            tax_rate = Decimal(item.withholding_tax_rate or 0)
            if confirmed:
                gross = Decimal(item.expected_gross_amount)
                tax = (gross * tax_rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
                net = gross - tax
            else:
                gross, tax, net = self._distribution_amounts(
                    quantity, Decimal(item.amount_per_unit), tax_rate,
                )
            before = (
                Decimal(item.eligible_quantity), Decimal(item.expected_gross_amount),
                Decimal(item.expected_tax_amount), Decimal(item.expected_net_amount),
            )
            after = (quantity, gross, tax, net)
            if before != after:
                item.eligible_quantity = quantity
                item.expected_gross_amount = gross
                item.expected_tax_amount = tax
                item.expected_net_amount = net
                recalculated += 1
        return recalculated

    def confirm_receipt(self, announcement_id: int, quantity: Decimal, gross: Decimal) -> dict:
        item = self.db.query(DistributionAnnouncement).filter(
            DistributionAnnouncement.id == announcement_id,
            DistributionAnnouncement.user_id == self.user_id,
        ).one_or_none()
        if item is None:
            raise ValueError("Distribution announcement not found.")
        gross = gross.quantize(CENT, rounding=ROUND_HALF_UP)
        tax_rate = Decimal(item.withholding_tax_rate or 0)
        tax = (gross * tax_rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        item.eligible_quantity = quantity
        item.expected_gross_amount = gross
        item.expected_tax_amount = tax
        item.expected_net_amount = gross - tax
        if CONFIRMED_RECEIPT_SOURCE not in item.source:
            item.source = f"{item.source} · {CONFIRMED_RECEIPT_SOURCE}"[:160]
        self.db.flush()
        _, repaired, _ = self._settle_due_distributions()
        self.db.commit()
        return {
            "announcement_id": item.id,
            "eligible_quantity": item.eligible_quantity,
            "gross_amount": item.expected_gross_amount,
            "tax_amount": item.expected_tax_amount,
            "net_amount": item.expected_net_amount,
            "currency_code": item.currency_code,
            "repaired": repaired,
        }

    def record_confirmed_receipt(self, portfolio_id: int, security_id: int,
                                 payment_date: date, quantity: Decimal,
                                 gross: Decimal, eligibility_date: date | None = None,
                                 withholding_tax_rate: Decimal | None = None,
                                 source: str | None = None) -> dict:
        """Create or update a broker-confirmed receipt without a live position."""
        portfolio = (self.db.query(Portfolio)
            .join(Entity, Entity.id == Portfolio.entity_id)
            .filter(Portfolio.id == portfolio_id, Entity.user_id == self.user_id)
            .one_or_none())
        if portfolio is None:
            raise ValueError("Portfolio not found.")
        security = self.db.query(Security).filter(
            Security.id == security_id, Security.is_active.is_(True),
        ).one_or_none()
        if security is None:
            raise ValueError("Security not found.")

        quantity = Decimal(quantity)
        gross = Decimal(gross).quantize(CENT, rounding=ROUND_HALF_UP)
        if quantity <= 0 or gross <= 0:
            raise ValueError("Quantity and gross amount must be greater than zero.")
        eligible_on = eligibility_date or payment_date
        user = self.db.query(User).filter(User.id == self.user_id).one()
        broker = self.db.query(Broker).filter(Broker.id == portfolio.broker_id).one_or_none()
        tax_rate = (
            Decimal(withholding_tax_rate)
            if withholding_tax_rate is not None
            else Decimal(str(
                broker.dividend_withholding_tax_rate
                if broker and broker.dividend_withholding_tax_rate is not None
                else user.default_dividend_withholding_tax_rate or 0
            ))
        )
        fingerprint = f"confirmed:{portfolio.id}:{security.id}:{payment_date.isoformat()}"
        item = (self.db.query(DistributionAnnouncement)
            .filter(DistributionAnnouncement.user_id == self.user_id,
                    DistributionAnnouncement.portfolio_id == portfolio.id,
                    DistributionAnnouncement.security_id == security.id,
                    DistributionAnnouncement.payment_date == payment_date)
            .order_by(DistributionAnnouncement.id)
            .first())
        if item is None:
            item = DistributionAnnouncement(
                user_id=self.user_id,
                portfolio_id=portfolio.id,
                security_id=security.id,
                fingerprint=fingerprint,
            )
            self.db.add(item)
        item.announcement_date = min(date.today(), payment_date)
        item.eligibility_date = eligible_on
        item.payment_date = payment_date
        item.amount_per_unit = (gross / quantity).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
        item.eligible_quantity = quantity
        item.expected_gross_amount = gross
        item.withholding_tax_rate = tax_rate
        item.expected_tax_amount = Decimal("0.00")
        item.expected_net_amount = gross
        item.currency_code = security.currency_code
        item.frequency = "IRREGULAR"
        item.source = (source or "Broker SMS")[:160]
        item.status = "AWAITING_RECEIPT"
        item.last_checked_at = datetime.now(UTC)
        self.db.flush()
        return self.confirm_receipt(item.id, quantity, gross)

    def _reconcile_existing_distribution(self, entry: JournalEntry, portfolio: Portfolio,
                                         gross: Decimal, tax: Decimal, net: Decimal,
                                         resolver: AccountResolver) -> bool:
        """Correct an auto-posted distribution after quantity/tax recalculation."""
        cash_account = resolver.get_brokerage_cash_account()
        dividend_account = resolver.get_dividend_income_account()
        tax_account = resolver.get_by_name("Taxes", fallback_code=5800)
        lines = {line.account_id: line for line in self.db.query(JournalLine).filter(
            JournalLine.journal_entry_id == entry.id,
        ).all()}
        old_net = Decimal(lines[cash_account.id].debit) if cash_account.id in lines else Decimal("0.00")
        changed = old_net != net

        def set_line(account_id: int, debit: Decimal, credit: Decimal) -> None:
            nonlocal changed
            line = lines.get(account_id)
            if debit == 0 and credit == 0:
                if line is not None:
                    self.db.delete(line)
                    changed = True
                return
            if line is None:
                self.db.add(JournalLine(journal_entry_id=entry.id, account_id=account_id, debit=debit, credit=credit))
                changed = True
                return
            if Decimal(line.debit) != debit or Decimal(line.credit) != credit:
                line.debit = debit
                line.credit = credit
                changed = True

        set_line(cash_account.id, net, Decimal("0.00"))
        set_line(tax_account.id, tax, Decimal("0.00"))
        set_line(dividend_account.id, Decimal("0.00"), gross)
        if old_net != net:
            portfolio.cash_balance += net - old_net
        return changed

    def _settle_due_distributions(self) -> tuple[int, int, Decimal]:
        """Temporarily treat every known due distribution as received.

        The owner confirmed that all broker distributions through today were
        received. SMS matching will replace this temporary confirmation policy.
        Existing journal references keep this operation idempotent.
        """
        today = date.today()
        cutoff = today - timedelta(days=365)
        rows = (self.db.query(DistributionAnnouncement, Security, Portfolio)
            .join(Security, Security.id == DistributionAnnouncement.security_id)
            .join(Portfolio, Portfolio.id == DistributionAnnouncement.portfolio_id)
            .join(Entity, Entity.id == Portfolio.entity_id)
            .filter(
                DistributionAnnouncement.user_id == self.user_id,
                DistributionAnnouncement.payment_date <= today,
                DistributionAnnouncement.payment_date >= cutoff,
                or_(Portfolio.verified_distributions_only.is_(False),
                    DistributionAnnouncement.source.contains(CONFIRMED_RECEIPT_SOURCE)),
            )
            .all())
        resolver = AccountResolver(self.db)
        ledger = LedgerService(self.db)
        received = 0
        repaired = 0
        received_total = Decimal("0.00")
        for item, security, portfolio in rows:
            broker_reference = f"broker-dividend:{portfolio.id}:{security.id}:{item.payment_date}"
            if self.db.query(JournalEntry.id).filter_by(
                user_id=self.user_id, related_reference=broker_reference,
            ).first():
                item.status = "RECEIVED"
                continue
            reference = f"{security.symbol}·distribution:{item.id}"
            existing = self.db.query(JournalEntry).filter(
                JournalEntry.user_id == self.user_id,
                JournalEntry.related_reference == reference,
            ).first()
            gross = Decimal(item.expected_gross_amount or 0).quantize(CENT, rounding=ROUND_HALF_UP)
            tax = Decimal(item.expected_tax_amount or 0).quantize(CENT, rounding=ROUND_HALF_UP)
            net = Decimal(item.expected_net_amount if item.expected_net_amount is not None else gross - tax).quantize(CENT, rounding=ROUND_HALF_UP)
            if gross <= 0 or net < 0 or gross != net + tax:
                continue
            if existing:
                if self._reconcile_existing_distribution(existing, portfolio, gross, tax, net, resolver):
                    repaired += 1
                item.status = "RECEIVED"
                continue
            cash_account = resolver.get_brokerage_cash_account()
            dividend_account = resolver.get_dividend_income_account()
            tax_account = resolver.get_by_name("Taxes", fallback_code=5800)
            lines = [JournalLineInput(account_id=cash_account.id, debit=net)]
            if tax:
                lines.append(JournalLineInput(account_id=tax_account.id, debit=tax))
            lines.append(JournalLineInput(account_id=dividend_account.id, credit=gross))
            portfolio.cash_balance += net
            item.status = "RECEIVED"
            ledger.post(
                user_id=self.user_id,
                description=f"{security.symbol} dividend received · {portfolio.name}",
                transaction_date=datetime.combine(item.payment_date, time.min, tzinfo=UTC),
                lines=lines,
                related_reference=reference,
            )
            received += 1
            received_total += net
        return received, repaired, received_total

    def sync(self, symbol: str | None = None) -> dict:
        user = self.db.query(User).filter(User.id == self.user_id).one()
        query = (self.db.query(Position, Security, Portfolio, Broker)
            .join(Security, Security.id == Position.security_id)
            .join(Portfolio, Portfolio.id == Position.portfolio_id)
            .outerjoin(Broker, Broker.id == Portfolio.broker_id)
            .join(Entity, Entity.id == Portfolio.entity_id)
            .filter(Entity.user_id == self.user_id, Portfolio.verified_distributions_only.is_(False),
                    Position.quantity >= 0, Security.security_type.in_(["STOCK", "ETF", "REIT", "MUTUAL_FUND"])))
        if symbol:
            query = query.filter(Security.symbol == symbol.upper())
        rows = query.all()
        created = updated = 0
        checked: list[str] = []
        for position, security, portfolio, broker in rows:
            providers = [VerifiedFundDistributionProvider()]
            if security.currency_code == "SAR":
                providers.append(VerifiedSaudiExchangeDistributionProvider())
            providers.append(YahooDistributionProvider(settings.MARKET_PRICE_REQUEST_TIMEOUT_SECONDS))
            events, sources = MultiSourceDistributionProvider(providers).get_events(security.market_symbol or security.symbol)
            checked.extend(f"{security.symbol}:{source}" for source in sources)
            if not events:
                continue
            for event in events:
                eligibility = event.eligibility_date or event.distribution_date
                quantity = max(Decimal("0"), self._eligible_quantity(position, eligibility))
                if quantity <= 0:
                    continue
                tax_rate = Decimal(str(broker.dividend_withholding_tax_rate if broker and broker.dividend_withholding_tax_rate is not None else user.default_dividend_withholding_tax_rate or 0))
                gross, tax, net = self._distribution_amounts(quantity, event.amount_per_unit, tax_rate)
                fingerprint = f"{portfolio.id}:{security.id}:{eligibility.isoformat()}:{event.distribution_date.isoformat()}:{event.amount_per_unit.normalize()}"
                item = self.db.query(DistributionAnnouncement).filter_by(user_id=self.user_id, fingerprint=fingerprint).one_or_none()
                if item is None:
                    item = DistributionAnnouncement(user_id=self.user_id, portfolio_id=portfolio.id, security_id=security.id, fingerprint=fingerprint)
                    self.db.add(item); created += 1
                else:
                    updated += 1
                receipt_confirmed = CONFIRMED_RECEIPT_SOURCE in (item.source or "")
                item.announcement_date = min(date.today(), eligibility)
                item.eligibility_date = eligibility
                item.payment_date = event.distribution_date
                item.amount_per_unit = event.amount_per_unit
                if not receipt_confirmed:
                    item.eligible_quantity = quantity
                    item.expected_gross_amount = gross
                    item.withholding_tax_rate = tax_rate
                    item.expected_tax_amount = tax
                    item.expected_net_amount = net
                item.currency_code = security.currency_code
                item.frequency = event.frequency
                if not receipt_confirmed:
                    item.source = event.source
                if item.status != "RECEIVED":
                    item.status = "AWAITING_RECEIPT" if event.distribution_date <= date.today() else "ANNOUNCED"
                item.last_checked_at = datetime.now(UTC)
        # Revisit all known events, including events no longer returned by a
        # provider and holdings sold after their record date.
        recalculated = self._refresh_known_announcement_amounts()
        # SessionLocal disables autoflush. Persist newly discovered paid events
        # to the transaction before querying the due-payment settlement batch.
        self.db.flush()
        received, repaired, received_amount = self._settle_due_distributions()
        self.db.commit()
        return {"positions_checked": len(rows), "created": created, "updated": updated,
                "recalculated": recalculated, "received": received, "repaired": repaired,
                "received_net_amount": received_amount,
                "sources_checked": checked}

    def list(self, days: int = 730, include_received: bool = True) -> list[dict]:
        query = (self.db.query(DistributionAnnouncement, Security, Portfolio)
            .join(Security, Security.id == DistributionAnnouncement.security_id)
            .join(Portfolio, Portfolio.id == DistributionAnnouncement.portfolio_id)
            .filter(DistributionAnnouncement.user_id == self.user_id,
                    DistributionAnnouncement.payment_date >= date.today().replace(year=date.today().year - 1))
            .order_by(DistributionAnnouncement.payment_date.desc()))
        if not include_received:
            query = query.filter(DistributionAnnouncement.status != "RECEIVED")
        return [{
            "announcement_id": item.id, "position_id": position.id if (position := self.db.query(Position).filter_by(portfolio_id=item.portfolio_id, security_id=item.security_id).first()) else 0,
            "security_id": security.id, "symbol": security.symbol, "name": security.name,
            "portfolio_id": portfolio.id, "portfolio_name": portfolio.name,
            "announcement_date": item.announcement_date, "eligibility_date": item.eligibility_date,
            "distribution_date": item.payment_date, "payment_date": item.payment_date,
            "amount_per_unit": item.amount_per_unit, "eligible_quantity": item.eligible_quantity,
            "expected_amount": item.expected_gross_amount, "withholding_tax_rate": item.withholding_tax_rate,
            "expected_tax_amount": item.expected_tax_amount, "expected_net_amount": item.expected_net_amount,
            "currency_code": item.currency_code, "frequency": item.frequency, "source": item.source,
            "status": item.status, "days_until": (item.payment_date - date.today()).days,
        } for item, security, portfolio in query.all()]
