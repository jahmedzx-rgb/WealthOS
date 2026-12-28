from collections import defaultdict

from app.mobile_bridge.parser import snb_capital_execution


def source_execution(item):
    parts = (item.source_text or "").split(" | ", 3)
    if len(parts) == 4:
        return snb_capital_execution(parts[1], parts[3])
    sender, separator, body = (item.description or "").partition(" · ")
    return snb_capital_execution(sender, body) if separator else None


def reconcile_snb_capital_orders(operations, keys):
    """Keep the cumulative final report as the sole actionable draft for each order."""
    orders = defaultdict(list)
    for row in operations:
        if row.status not in {"PENDING", "CONFIRMED", "AWAITING_FINAL"}:
            continue
        execution = source_execution(row)
        if execution is not None and execution.key in keys:
            orders[execution.key].append((row, execution))

    affected_batches = set()
    for notices in orders.values():
        confirmed = [(row, fill) for row, fill in notices if row.status == "CONFIRMED"]
        finals = [(row, fill) for row, fill in notices if not fill.partial]
        confirmed_final = next((row for row, fill in confirmed if not fill.partial), None)
        final = max(finals, key=lambda pair: (pair[1].quantity, -pair[0].id), default=None)
        for row, fill in notices:
            if row.status == "CONFIRMED":
                continue
            affected_batches.add(row.batch_id)
            if confirmed_final:
                row.status = "DUPLICATE"
                for field in ("posting_reference", "matched_entity_type", "matched_entity_id", "posted_at"):
                    setattr(row, field, getattr(confirmed_final, field))
            elif final is None:
                row.status = "AWAITING_FINAL"
            elif row is final[0]:
                row.status = "PENDING"
                if confirmed and row.manual_operation_type is None:
                    # A historical partial was posted separately. The cumulative
                    # amount cannot be approved as a second full trade.
                    row.operation_type = "Unclassified"
            else:
                row.status = "DUPLICATE"
    return affected_batches
