import sqlite3
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

DB_URL = "sqlite:///./asset_manager.db"
engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False},
)

# Import models to ensure they're registered
import sys
sys.path.insert(0, 'c:\\Users\\admin\\Documents\\Python software dev\\Virtual Assistent')

from app.db import Base

# Create all tables
Base.metadata.create_all(bind=engine)
print('All tables created/updated successfully')
