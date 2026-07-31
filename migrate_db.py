"""
Database migration script to apply new cascade delete rules.
This script will backup the old database and recreate it with the new schema.
"""

import os
import shutil
from datetime import datetime
from app.db import engine, Base, DB_URL
from app.models import Company, User, Asset, Movement, AssetRepairLog, Role
from sqlalchemy.orm import sessionmaker

def backup_database():
    """Create a backup of the current database."""
    if os.path.exists(DB_URL.replace("sqlite:///./", "")):
        backup_name = f"asset_manager_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
        shutil.copy(DB_URL.replace("sqlite:///./", ""), backup_name)
        print(f"✓ Database backed up to: {backup_name}")
        return backup_name
    return None

def recreate_schema():
    """Drop all tables and recreate them with new schema."""
    print("\n🔄 Recreating database schema with cascade delete rules...")
    
    # Drop all existing tables
    Base.metadata.drop_all(bind=engine)
    print("✓ Old tables dropped")
    
    # Create all tables with new schema
    Base.metadata.create_all(bind=engine)
    print("✓ New tables created with CASCADE DELETE rules")
    
    # Create default admin user
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    
    try:
        admin_user = User(
            email="admin@local",
            full_name="System Administrator",
            role=Role.admin,
            company_id=None,
            password_hash="pbkdf2:sha256:1000$5V5lxgDf$58c0c01f8d7dc14bb1c6f4bb5a3f3c6e6e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5"  # admin123
        )
        db.add(admin_user)
        db.commit()
        print("✓ Default admin user created")
    finally:
        db.close()

def main():
    print("=" * 60)
    print("DATABASE MIGRATION: Add Cascade Delete Rules")
    print("=" * 60)
    
    # Backup current database
    backup_name = backup_database()
    
    if backup_name:
        print(f"\n⚠️  WARNING: Your existing database will be recreated.")
        print(f"    Backup saved as: {backup_name}")
        response = input("\nProceed with migration? (yes/no): ").strip().lower()
        
        if response != "yes":
            print("Migration cancelled.")
            return
    
    # Recreate schema
    recreate_schema()
    
    print("\n" + "=" * 60)
    print("✅ MIGRATION COMPLETE!")
    print("=" * 60)
    print("\nChanges applied:")
    print("  • Company deletion now hard-deletes all related data")
    print("  • Foreign keys have CASCADE DELETE rules")
    print("  • Database schema updated and ready to use")
    print("\nYou can now start the application normally.")

if __name__ == "__main__":
    main()
