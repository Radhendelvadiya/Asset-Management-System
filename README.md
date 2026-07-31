# Asset Management (Python)

Corporate-friendly **asset management** web app built in **Python**:

- Role-based access: **Admin (Developer)** → **Company** → **Owner** → **Manager** → **User**
- Manage assets (add/edit/retire)
- Track **incoming / outgoing** asset movements
- Export assets + movements to **Excel**
- Clean UI (Tailwind) + fast interactions (HTMX)
- SQLite database (easy to run locally)

## Quick start (Windows / PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# start server
python -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000`.

## First login (bootstrap admin)

On first run, the app auto-creates a default Admin user:

- Email: `admin@local`
- Password: `admin123`

You should change this immediately in production.

## Project structure

- `app/main.py`: FastAPI routes + pages
- `app/db.py`: database engine/session
- `app/models.py`: SQLAlchemy models (Company/User/Asset/Movement)
- `app/security.py`: password hashing + auth helpers
- `app/templates/`: HTML templates (Tailwind + HTMX)
- `app/static/`: small CSS

