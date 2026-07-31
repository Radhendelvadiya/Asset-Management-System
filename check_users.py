import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from app.db import SessionLocal
from app.models import User, Company
from sqlalchemy import select

db = SessionLocal()
companies = db.scalars(select(Company)).all()
cmap = {c.id: c.name for c in companies}

print("=== Companies ===")
for c in companies:
    print(f"  id={c.id}  name={c.name}  active={c.is_active}")

print("\n=== Users (first 15) ===")
users = db.scalars(select(User).limit(15)).all()
for u in users:
    cname = cmap.get(u.company_id, "(no company)")
    print(f"  email={u.email:<35} role={u.role.value:<10} company_id={str(u.company_id):<6} -> {cname}")

db.close()
