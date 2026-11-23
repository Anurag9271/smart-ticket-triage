
from sqlalchemy import inspect
from database import engine
from models import Ticket



def test_tickets_table_matches_model():
    inspector = inspect(engine)

    assert inspector.has_table("tickets")

    # Get the actual PostgreSQL table columns.
    database_columns = {
        column["name"]
        for column in inspector.get_columns("tickets")
    }

    # Get the columns defined in the SQLAlchemy model.
    model_columns = {
        column.name
        for column in Ticket.__table__.columns
    }

    # The database schema must match the model.
    assert database_columns == model_columns

