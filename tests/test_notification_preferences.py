from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.database.model_registry  # noqa: F401
from app.api.v1.account import ReadNotificationsRequest, mark_notifications_read, read_notifications
from app.core.models import User
from app.database.base import Base


def test_read_notification_state_is_account_scoped_and_merged():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    user = User(email="owner@example.test", full_name="Owner")
    session.add(user)
    session.commit()

    assert read_notifications(user) == {"read_notification_ids": []}
    first = mark_notifications_read(ReadNotificationsRequest(notification_ids=["rent-12"]), user, session)
    second = mark_notifications_read(ReadNotificationsRequest(notification_ids=["card-44"]), user, session)
    duplicate = mark_notifications_read(ReadNotificationsRequest(notification_ids=["rent-12", "card-44"]), user, session)

    assert first == {"read_notification_ids": ["rent-12"]}
    assert second == {"read_notification_ids": ["rent-12", "card-44"]}
    assert duplicate == second
    session.close()
