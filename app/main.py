from __future__ import annotations

from datetime import datetime
from io import BytesIO
from collections import defaultdict
import secrets
from datetime import timedelta
from typing import Any
from urllib.parse import quote_plus

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.exception_handlers import http_exception_handler as fastapi_http_exception_handler
from itsdangerous import BadSignature, URLSafeSerializer
from openpyxl import Workbook
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .db import Base, SessionLocal, engine, get_db
from .models import Asset, AssetRepairLog, AssetStatus, Company, Movement, MovementType, RepairStatus, Role, Ticket, TicketType, TicketPriority, TicketStatus, User, AssetRequest, AssetRequestStatus
from .security import hash_password, verify_password


app = FastAPI(title="Asset Management")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

_serializer = URLSafeSerializer("change-me-in-production", salt="session")

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    if exc.status_code == 401 and request.method == "GET":
        if request.url.path.startswith("/admin"):
            return RedirectResponse("/admin/login", status_code=302)
        return RedirectResponse("/login", status_code=302)
    return await fastapi_http_exception_handler(request, exc)


def _set_session(response: Response, user_id: int) -> None:
    token = _serializer.dumps({"user_id": user_id})
    response.set_cookie("session", token, httponly=True, samesite="lax")


def _clear_session(response: Response) -> None:
    response.delete_cookie("session")


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get("session")
    if not token:
        raise HTTPException(status_code=401)
    try:
        data = _serializer.loads(token)
    except BadSignature as e:
        raise HTTPException(status_code=401) from e

    user = db.get(User, data.get("user_id"))
    if not user or not user.is_active:
        raise HTTPException(status_code=401)
    return user


def require_role(*roles: Role):
    def _dep(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=403)
        return user

    return _dep


def _ensure_bootstrap_admin(db: Session) -> None:
    exists = db.scalar(select(User.id).where(User.role == Role.admin))
    if exists:
        return
    admin = User(
        company_id=None,
        email="admin@local",
        full_name="Default Admin",
        role=Role.admin,
        password_hash=hash_password("admin123"),
        is_active=True,
    )
    db.add(admin)
    db.commit()


@app.on_event("startup")
def startup() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        _ensure_bootstrap_admin(db)
    finally:
        db.close()


def _render(request: Request, template: str, title: str, user: User | None, **context: Any):
    return templates.TemplateResponse(template, {"request": request, "title": title, "user": user, **context})


def _group_assets_by_category(assets: list[Asset]) -> list[dict[str, Any]]:
    grouped: dict[str, list[Asset]] = defaultdict(list)
    for asset in assets:
        category = (asset.category or "").strip() or "Uncategorized"
        grouped[category].append(asset)
    return [
        {"category": category, "assets": grouped[category]}
        for category in sorted(grouped.keys(), key=lambda value: (value == "Uncategorized", value.lower()))
    ]


def _normalize_category(value: str | None) -> str:
    return (value or "").strip().lower()


def _asset_category_matches(asset: Asset, selected_category: str) -> bool:
    if not selected_category:
        return True
    asset_category = (asset.category or "").strip()
    if selected_category == "uncategorized":
        return asset_category == ""
    return asset_category.lower() == selected_category


def _filter_assets(assets: list[Asset], search_term: str, selected_category: str) -> list[Asset]:
    term = search_term.strip().lower()
    category_key = _normalize_category(selected_category)

    filtered: list[Asset] = []
    for asset in assets:
        if not _asset_category_matches(asset, category_key):
            continue

        if term:
            assigned_name = ""
            if asset.assigned_to:
                assigned_name = f"{asset.assigned_to.full_name or ''} {asset.assigned_to.email or ''}".strip().lower()
            haystack = " ".join(
                [
                    (asset.name or "").lower(),
                    (asset.asset_tag or "").lower(),
                    (asset.description or "").lower(),
                    assigned_name,
                ]
            )
            if term not in haystack:
                continue

        filtered.append(asset)

    return filtered


@app.get("/", response_class=HTMLResponse)
def home(request: Request, user: User = Depends(get_current_user)):
    return RedirectResponse("/dashboard", status_code=302)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request, "title": "Company Login"})


@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    return templates.TemplateResponse("admin_login.html", {"request": request, "title": "Admin Login"})


@app.post("/login")
def company_login(
    request: Request,
    company: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    company_row = db.scalar(select(Company).where(Company.name == company.strip(), Company.is_active == True))  # noqa: E712
    if not company_row:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "title": "Company Login", "error": "Invalid company name."},
            status_code=400,
        )
    user = db.scalar(
        select(User).where(
            User.company_id == company_row.id,
            User.email == email.strip().lower(),
            User.is_active == True,  # noqa: E712
        )
    )
    if not user or user.role == Role.admin or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "title": "Company Login", "error": "Invalid credentials."},
            status_code=400,
        )
    resp = RedirectResponse("/dashboard", status_code=302)
    _set_session(resp, user.id)
    return resp


@app.post("/admin/login")
def admin_login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.scalar(
        select(User).where(User.email == email.strip().lower(), User.is_active == True, User.role == Role.admin)  # noqa: E712
    )
    if not user or not verify_password(password, user.password_hash):
        return templates.TemplateResponse(
            "admin_login.html",
            {"request": request, "title": "Admin Login", "error": "Invalid credentials."},
            status_code=400,
        )
    resp = RedirectResponse("/dashboard", status_code=302)
    _set_session(resp, user.id)
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=302)
    _clear_session(resp)
    return resp


# ---- Forgot / Reset password (no email integration yet) ----
@app.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse("forgot_password.html", {"request": request, "title": "Forgot Password"})


@app.post("/forgot-password", response_class=HTMLResponse)
def forgot_password_submit(
    request: Request,
    company: str = Form(...),
    email: str = Form(...),
    db: Session = Depends(get_db),
):
    company_row = db.scalar(select(Company).where(Company.name == company.strip(), Company.is_active == True))  # noqa: E712
    if not company_row:
        return templates.TemplateResponse(
            "forgot_password.html",
            {"request": request, "title": "Forgot Password", "error": "Company not found."},
            status_code=400,
        )
    user = db.scalar(
        select(User).where(
            User.company_id == company_row.id,
            User.email == email.strip().lower(),
            User.is_active == True,  # noqa: E712
            User.role != Role.admin,
        )
    )
    # Security: don't reveal if user exists. Provide a local reset link token for dev/demo usage.
    token = secrets.token_urlsafe(24)
    if user:
        reset_url = f"/reset-password/{token}"
        # Store token in memory cookie (demo) to avoid new table; real systems use DB + email.
        resp = templates.TemplateResponse(
            "forgot_password.html",
            {
                "request": request,
                "title": "Forgot Password",
                "message": "Reset link generated (demo mode).",
                "reset_url": reset_url,
            },
        )
        resp.set_cookie(
            f"pwreset_{token}",
            str(user.id),
            httponly=True,
            samesite="lax",
            max_age=int(timedelta(minutes=15).total_seconds()),
        )
        return resp
    return templates.TemplateResponse(
        "forgot_password.html",
        {"request": request, "title": "Forgot Password", "message": "If the account exists, a reset link was created."},
    )


@app.get("/reset-password/{token}", response_class=HTMLResponse)
def reset_password_page(request: Request, token: str):
    return templates.TemplateResponse(
        "reset_password.html",
        {"request": request, "title": "Reset Password", "token": token},
    )


@app.post("/reset-password/{token}")
def reset_password_submit(
    request: Request,
    token: str,
    new_password: str = Form(...),
    db: Session = Depends(get_db),
):
    user_id = request.cookies.get(f"pwreset_{token}")
    if not user_id:
        return templates.TemplateResponse(
            "reset_password.html",
            {"request": request, "title": "Reset Password", "token": token, "error": "Reset link expired."},
            status_code=400,
        )
    user = db.get(User, int(user_id))
    if not user or not user.is_active or user.role == Role.admin:
        raise HTTPException(status_code=400)
    user.password_hash = hash_password(new_password)
    db.add(user)
    db.commit()
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(f"pwreset_{token}")
    return resp


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    company = db.get(Company, user.company_id) if user.company_id else None
    
    if user.role == Role.admin:
        # Admin Dashboard - Platform stats only (NO company ticket access)
        total_companies = int(db.scalar(select(func.count()).select_from(Company)) or 0)
        total_users = int(db.scalar(select(func.count()).select_from(User)) or 0)
        stats = {
            "total_companies": total_companies,
            "total_users": total_users,
        }
        # Admin does NOT see company tickets - only platform management
        recent_tickets = []
    elif user.role in (Role.manager, Role.owner, Role.company):
        # Manager/Owner/Company Dashboard - Company stats
        team_count = int(
            db.scalar(select(func.count()).select_from(User).where(User.company_id == user.company_id)) or 0
        )
        assets_count = int(
            db.scalar(select(func.count()).select_from(Asset).where(Asset.company_id == user.company_id)) or 0
        )
        total_tickets = int(
            db.scalar(select(func.count()).select_from(Ticket).where(Ticket.company_id == user.company_id)) or 0
        )
        open_tickets = int(
            db.scalar(
                select(func.count()).select_from(Ticket)
                .where((Ticket.company_id == user.company_id) & (Ticket.status == TicketStatus.open))
            ) or 0
        )
        stats = {
            "team_count": team_count,
            "assets_count": assets_count,
            "total_tickets": total_tickets,
            "open_tickets": open_tickets,
        }
        recent_tickets = (
            db.scalars(
                select(Ticket)
                .where(Ticket.company_id == user.company_id)
                .order_by(desc(Ticket.created_at))
                .limit(10)
            )
            .all()
        )
    else:
        # User Dashboard - Personal stats (tickets only, no assets in this system)
        my_tickets_count = int(
            db.scalar(select(func.count()).select_from(Ticket).where(Ticket.created_by_user_id == user.id)) or 0
        )
        my_open_tickets = int(
            db.scalar(
                select(func.count()).select_from(Ticket)
                .where((Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.open))
            ) or 0
        )
        my_resolved_tickets = int(
            db.scalar(
                select(func.count()).select_from(Ticket)
                .where((Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.resolved))
            ) or 0
        )
        my_closed_tickets = int(
            db.scalar(
                select(func.count()).select_from(Ticket)
                .where((Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.closed))
            ) or 0
        )
        stats = {
            "my_tickets_count": my_tickets_count,
            "my_open_tickets": my_open_tickets,
            "my_resolved_tickets": my_resolved_tickets,
            "my_closed_tickets": my_closed_tickets,
        }
        recent_tickets = (
            db.scalars(
                select(Ticket)
                .where(Ticket.created_by_user_id == user.id)
                .order_by(desc(Ticket.created_at))
                .limit(10)
            )
            .all()
        )
    
    return _render(
        request,
        "dashboard.html",
        "Dashboard",
        user,
        company=company,
        stats=stats,
        recent_tickets=recent_tickets,
    )


# --- Companies (admin) ---
@app.get("/companies", response_class=HTMLResponse)
def companies_page(request: Request, db: Session = Depends(get_db), user: User = Depends(require_role(Role.admin))):
    companies = db.scalars(select(Company).order_by(Company.name)).all()
    return _render(request, "companies.html", "Companies", user, companies=companies)


@app.post("/companies")
def companies_create(
    name: str = Form(...),
    admin_email: str = Form(...),
    admin_full_name: str = Form(""),
    admin_password: str = Form(...),
    create_super_admin: bool = Form(False),
    super_admin_email: str = Form(""),
    super_admin_full_name: str = Form(""),
    super_admin_password: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    # Validate company name
    if not name or not name.strip():
        raise HTTPException(status_code=400, detail="Company name is required.")
    
    # Create company
    c = Company(name=name.strip())
    db.add(c)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Company name already exists.")

    # Create company admin user
    first_user = User(
        company_id=c.id,
        email=admin_email.strip().lower(),
        full_name=admin_full_name.strip(),
        role=Role.company,
        password_hash=hash_password(admin_password),
        is_active=True,
    )
    db.add(first_user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Company admin email already exists.")

    # Optionally create a platform super admin
    if create_super_admin:
        if not super_admin_email or not super_admin_password:
            raise HTTPException(status_code=400, detail="Super admin email and password are required.")
        
        super_admin = User(
            company_id=None,
            email=super_admin_email.strip().lower(),
            full_name=super_admin_full_name.strip() or "Platform Super Admin",
            role=Role.admin,
            password_hash=hash_password(super_admin_password),
            is_active=True,
        )
        db.add(super_admin)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=400, detail="Super admin email already exists.")

    return RedirectResponse("/companies", status_code=303)


@app.post("/companies/{company_id}/delete")
def companies_delete(
    company_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_role(Role.admin)),
):
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(status_code=404, detail="Company not found.")
    
    # Hard delete: Remove company and all cascading data (users, assets, movements, repairs)
    # Cascade deletes are configured in the models
    db.delete(company)
    db.commit()
    
    return RedirectResponse("/companies", status_code=303)


@app.get("/users", response_class=HTMLResponse)
def users_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        users = db.scalars(select(User).order_by(User.created_at.desc()).limit(200)).all()
        companies = db.scalars(select(Company).where(Company.is_active == True).order_by(Company.name)).all()  # noqa: E712
        # Use ALL companies (including inactive) for the name lookup so badges never fall back to "—"
        all_companies = db.scalars(select(Company).order_by(Company.name)).all()
        company_name_by_id = {c.id: c.name for c in all_companies}
        return _render(
            request,
            "users.html",
            "Users",
            user,
            users=users,
            companies=companies,
            company_name_by_id=company_name_by_id,
            admin_view=True,
        )

    # Company Admin, Owner, and Manager can view company users
    if user.role not in (Role.company, Role.owner, Role.manager):
        raise HTTPException(status_code=403, detail="You don't have permission to view users.")
    
    if not user.company_id:
        raise HTTPException(status_code=400)

    # Get all users in the company
    all_company_users = db.scalars(select(User).where(User.company_id == user.company_id).order_by(User.created_at.desc())).all()
    
    # Filter users based on current user's role
    if user.role == Role.company:
        # Company Admin sees all users in company
        users = all_company_users
    elif user.role == Role.owner:
        # Owner sees Owner, Manager, User (not Company Admin)
        users = [u for u in all_company_users if u.role in (Role.owner, Role.manager, Role.user)]
    elif user.role == Role.manager:
        # Manager sees User only
        users = [u for u in all_company_users if u.role == Role.user]
    else:
        users = all_company_users
    
    return _render(
        request,
        "users.html",
        "Users",
        user,
        users=users,
        companies=[],
        company_name_by_id={},
        admin_view=False,
        user_role=user.role.value,
    )


def _can_create_role(actor: User, target_role: Role) -> bool:
    """
    Check if actor can create a user with target_role.
    
    Rules:
    - Admin can create any role (admin, company, owner, manager, user)
    - Company Admin can create: Owner, Manager, User
    - Owner can create: Manager, User (NOT Owner, NOT Company Admin)
    - Manager can create: User (NOT Manager, NOT Owner, NOT Company Admin)
    - User cannot create anyone
    """
    if actor.role == Role.admin:
        return True  # Admin can create any role
    
    if actor.role == Role.company:
        # Company Admin can create Owner, Manager, User
        return target_role in (Role.owner, Role.manager, Role.user)
    
    if actor.role == Role.owner:
        # Owner can create Manager, User (NOT Owner or Company Admin)
        return target_role in (Role.manager, Role.user)
    
    if actor.role == Role.manager:
        # Manager can create User only (NOT Manager, Owner, or Company Admin)
        return target_role == Role.user
    
    return False  # User cannot create anyone


def _can_manage_user(actor: User, target: User) -> bool:
    """
    Check if actor can manage (view, edit, delete) target user.
    
    Rules:
    - Admin can manage anyone (except cannot delete self)
    - Company Admin can manage Owner, Manager, User in their company
    - Owner can manage Manager, User in their company (not Owner/Company Admin)
    - Manager can manage User in their company (not other Managers or higher)
    - User cannot manage anyone
    """
    if actor.role == Role.admin:
        return True  # Admin can manage any user
    
    if not actor.company_id or actor.company_id != target.company_id:
        return False  # Different companies = no access
    
    if target.id == actor.id:
        return False  # Cannot manage yourself
    
    if actor.role == Role.company:
        # Company Admin can manage Owner, Manager, User in same company
        return target.role in (Role.owner, Role.manager, Role.user)
    
    if actor.role == Role.owner:
        # Owner can manage Manager, User in same company (not Owner/Company Admin)
        return target.role in (Role.manager, Role.user)
    
    if actor.role == Role.manager:
        # Manager can manage User only in same company (not other Managers or higher)
        return target.role == Role.user
    
    return False  # Manager/User cannot manage others


@app.post("/users/{user_id}/delete")
def users_delete(
    user_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    
    # Cannot delete yourself
    if target.id == actor.id:
        raise HTTPException(status_code=400, detail="You cannot delete your own account.")
    
    # Permission: Actor can delete if:
    # 1. Actor is admin (can delete any user), OR
    # 2. Actor can manage the target user (company-scoped)
    can_delete = (
        actor.role == Role.admin or
        _can_manage_user(actor, target)
    )
    
    if not can_delete:
        raise HTTPException(status_code=403, detail="You don't have permission to delete this user.")
    
    # Soft-delete: deactivate the user
    target.is_active = False
    db.add(target)
    db.commit()
    return RedirectResponse("/users", status_code=303)


@app.post("/users/{user_id}/password")
def users_change_password(
    user_id: int,
    new_password: str = Form(...),
    db: Session = Depends(get_db),
    actor: User = Depends(get_current_user),
):
    target = db.get(User, user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found.")
    
    # Permission: Actor can change password if:
    # 1. Actor is admin (can change any user including admins), OR
    # 2. Actor is changing their own password, OR  
    # 3. Actor can manage the target user (company-scoped)
    can_change = (
        actor.role == Role.admin or
        actor.id == user_id or
        _can_manage_user(actor, target)
    )
    
    if not can_change:
        raise HTTPException(status_code=403, detail="You don't have permission to change this user's password.")
    
    # Validate password
    if not new_password or len(new_password) < 3:
        raise HTTPException(status_code=400, detail="Password must be at least 3 characters.")
    
    target.password_hash = hash_password(new_password)
    db.add(target)
    db.commit()
    return RedirectResponse("/users", status_code=303)


@app.post("/users")
def users_create(
    email: str = Form(...),
    full_name: str = Form(""),
    role: Role = Form(...),
    password: str = Form(...),
    company_id: int | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Validate email
    if not email or not email.strip():
        raise HTTPException(status_code=400, detail="Email is required.")
    
    email = email.strip().lower()
    
    # Check if user already exists in database (company-scoped check)
    # Get company_id first to know which company we're checking
    if user.role == Role.admin:
        # Admin can create users in any company or platform-wide
        if role == Role.admin:
            check_company_id = None
        else:
            check_company_id = company_id
    else:
        # Company Admin, Owner, Manager create in their own company
        check_company_id = user.company_id
    
    # Check for existing user
    existing_user = db.scalar(
        select(User).where(
            (User.email == email) & (User.company_id == check_company_id)
        )
    )
    
    if existing_user:
        if check_company_id:
            raise HTTPException(status_code=400, detail="User with this email already exists in your company. Please use a different email.")
        else:
            raise HTTPException(status_code=400, detail="User with this email already exists. Please use a different email.")
    
    # Validate password
    if not password or len(password) < 3:
        raise HTTPException(status_code=400, detail="Password must be at least 3 characters.")
    
    # Check if actor can create this role
    if not _can_create_role(user, role):
        if user.role == Role.admin:
            raise HTTPException(status_code=403, detail="Invalid role for user creation.")
        elif user.role == Role.company:
            raise HTTPException(status_code=403, detail="Company Admin can only create Owner, Manager, or User roles.")
        elif user.role == Role.owner:
            raise HTTPException(status_code=403, detail="Owner can only create Manager or User roles.")
        elif user.role == Role.manager:
            raise HTTPException(status_code=403, detail="Manager can only create User roles.")
        else:
            raise HTTPException(status_code=403, detail="You don't have permission to create users.")
    
    # Set company_id based on role and actor
    if user.role == Role.admin:
        # Admin can create any role with or without company
        if role == Role.admin:
            company_id = None
        elif not company_id:
            raise HTTPException(status_code=400, detail="Company is required for non-admin roles.")
    else:
        # Company Admin and Owner must create users in their own company
        company_id = user.company_id

    # Create user
    new_user = User(
        company_id=company_id,
        email=email,
        full_name=full_name.strip(),
        role=role,
        password_hash=hash_password(password),
        is_active=True,
    )
    db.add(new_user)
    db.commit()
    
    return RedirectResponse("/users", status_code=303)


# --- Dashboard ---
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        # Admin sees platform-wide summary
        total_users = db.scalar(select(func.count(User.id)))
        total_companies = db.scalar(select(func.count(Company.id)).where(Company.is_active == True))  # noqa: E712
        total_tickets = db.scalar(select(func.count(Ticket.id)))
        open_tickets = db.scalar(select(func.count(Ticket.id)).where(Ticket.status == TicketStatus.open))
        recent_tickets = db.scalars(select(Ticket).order_by(Ticket.created_at.desc()).limit(5)).all()
        
        return _render(
            request, "dashboard.html", "Dashboard", user,
            total_users=total_users,
            total_companies=total_companies,
            total_tickets=total_tickets,
            open_tickets=open_tickets,
            recent_tickets=recent_tickets,
            dashboard_type="admin"
        )
    
    if user.role in (Role.company, Role.owner, Role.manager):
        # Company-level managers see company summary
        company_users = db.scalar(select(func.count(User.id)).where(User.company_id == user.company_id))
        company_assets = db.scalar(select(func.count(Asset.id)).where(Asset.company_id == user.company_id))
        company_tickets = db.scalar(select(func.count(Ticket.id)).where(Ticket.company_id == user.company_id))
        open_tickets = db.scalar(select(func.count(Ticket.id)).where(
            (Ticket.company_id == user.company_id) & (Ticket.status == TicketStatus.open)
        ))
        recent_tickets = db.scalars(select(Ticket).where(Ticket.company_id == user.company_id).order_by(Ticket.created_at.desc()).limit(5)).all()
        
        return _render(
            request, "dashboard.html", "Dashboard", user,
            company_users=company_users,
            company_assets=company_assets,
            company_tickets=company_tickets,
            open_tickets=open_tickets,
            recent_tickets=recent_tickets,
            dashboard_type="manager"
        )
    
    if user.role == Role.user:
        # Normal user sees personal summary
        my_tickets = db.scalars(select(Ticket).where(Ticket.created_by_user_id == user.id).order_by(Ticket.created_at.desc()).limit(5)).all()
        open_tickets = db.scalar(select(func.count(Ticket.id)).where(
            (Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.open)
        ))
        resolved_tickets = db.scalar(select(func.count(Ticket.id)).where(
            (Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.resolved)
        ))
        my_assets = db.scalar(
            select(func.count(Asset.id)).where(
                (Asset.company_id == user.company_id) & (Asset.assigned_to_user_id == user.id)
            )
        )
        
        return _render(
            request, "dashboard.html", "Dashboard", user,
            my_tickets=my_tickets,
            open_tickets=open_tickets,
            resolved_tickets=resolved_tickets,
            my_assets=my_assets,
            dashboard_type="user"
        )
    
    raise HTTPException(status_code=403, detail="Unauthorized")


# --- Tickets ---
@app.get("/tickets", response_class=HTMLResponse)
def tickets_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    # Get status filter from query params
    status_filter = request.query_params.get("status", None)
    
    if user.role == Role.user:
        # Normal user sees their tickets only
        query = select(Ticket).where(Ticket.created_by_user_id == user.id)
        
        # Apply status filter if provided
        if status_filter:
            status_enum = TicketStatus(status_filter) if status_filter else None
            if status_enum:
                query = query.where(Ticket.status == status_enum)
        
        tickets = db.scalars(query.order_by(desc(Ticket.created_at))).all()
        
        # Count tickets by status
        all_tickets_count = int(db.scalar(select(func.count()).select_from(Ticket).where(Ticket.created_by_user_id == user.id)) or 0)
        open_count = int(db.scalar(select(func.count()).select_from(Ticket).where((Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.open))) or 0)
        in_progress_count = int(db.scalar(select(func.count()).select_from(Ticket).where((Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.in_progress))) or 0)
        resolved_count = int(db.scalar(select(func.count()).select_from(Ticket).where((Ticket.created_by_user_id == user.id) & (Ticket.status == TicketStatus.resolved))) or 0)
        
        # Only show assets assigned to this user
        user_assets = db.scalars(
            select(Asset).where(
                Asset.company_id == user.company_id,
                Asset.assigned_to_user_id == user.id,
            )
        ).all()
        
        return _render(
            request, "tickets.html", "My Tickets", user,
            tickets=tickets,
            view_type="user",
            status_filter=status_filter,
            all_tickets_count=all_tickets_count,
            open_count=open_count,
            in_progress_count=in_progress_count,
            resolved_count=resolved_count,
            user_assets=user_assets,
        )
    
    if user.role in (Role.company, Role.owner, Role.manager):
        # Managers see all company tickets
        query = select(Ticket).where(Ticket.company_id == user.company_id)
        
        # Apply status filter if provided
        if status_filter:
            try:
                status_enum = TicketStatus(status_filter)
                query = query.where(Ticket.status == status_enum)
            except ValueError:
                pass
        
        tickets = db.scalars(query.order_by(desc(Ticket.created_at))).all()
        
        # Count tickets by status
        all_tickets_count = int(db.scalar(select(func.count()).select_from(Ticket).where(Ticket.company_id == user.company_id)) or 0)
        open_count = int(db.scalar(select(func.count()).select_from(Ticket).where((Ticket.company_id == user.company_id) & (Ticket.status == TicketStatus.open))) or 0)
        in_progress_count = int(db.scalar(select(func.count()).select_from(Ticket).where((Ticket.company_id == user.company_id) & (Ticket.status == TicketStatus.in_progress))) or 0)
        resolved_count = int(db.scalar(select(func.count()).select_from(Ticket).where((Ticket.company_id == user.company_id) & (Ticket.status == TicketStatus.resolved))) or 0)
        
        # Company roles can ticket against any asset in their company
        user_assets = db.scalars(select(Asset).where(Asset.company_id == user.company_id)).all()
        
        return _render(
            request, "tickets.html", "All Tickets", user,
            tickets=tickets,
            view_type="manager",
            status_filter=status_filter,
            all_tickets_count=all_tickets_count,
            open_count=open_count,
            in_progress_count=in_progress_count,
            resolved_count=resolved_count,
            user_assets=user_assets,
        )
    
    if user.role == Role.admin:
        # Admin (super admin) does not have access to view company tickets
        # They can manage platform-level things through the admin interface
        return RedirectResponse("/dashboard", status_code=303)
    
    raise HTTPException(status_code=403)


@app.post("/tickets")
def tickets_create(
    ticket_type: TicketType = Form(...),
    priority: TicketPriority = Form(...),
    title: str = Form(...),
    description: str = Form(...),
    asset_id: int | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Validate
    if not title or not title.strip():
        raise HTTPException(status_code=400, detail="Title is required.")
    if not description or not description.strip():
        raise HTTPException(status_code=400, detail="Description is required.")
    
    # Normal users can only create tickets
    if user.role not in (Role.user, Role.manager, Role.company, Role.owner):
        raise HTTPException(status_code=403, detail="You don't have permission to create tickets.")
    
    if not user.company_id:
        raise HTTPException(status_code=400, detail="You must belong to a company.")
    
    # Verify asset belongs to company if provided
    if asset_id:
        asset = db.get(Asset, asset_id)
        if not asset or asset.company_id != user.company_id:
            raise HTTPException(status_code=400, detail="Invalid asset.")
        if user.role == Role.user and asset.assigned_to_user_id != user.id:
            raise HTTPException(status_code=400, detail="You can only raise tickets for assets assigned to you.")
    
    # Create ticket
    ticket = Ticket(
        company_id=user.company_id,
        asset_id=asset_id,
        created_by_user_id=user.id,
        ticket_type=ticket_type,
        priority=priority,
        status=TicketStatus.open,
        title=title.strip(),
        description=description.strip(),
    )
    db.add(ticket)
    db.commit()
    
    return RedirectResponse("/tickets", status_code=303)


@app.get("/tickets/{ticket_id}", response_class=JSONResponse)
def tickets_get_detail(
    ticket_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get ticket details as JSON"""
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found.")
    
    # Permission check - user can only see tickets they created, managers/owners see company tickets
    if user.role == Role.user and ticket.created_by_user_id != user.id:
        raise HTTPException(status_code=403, detail="You don't have permission to view this ticket.")
    elif user.role in (Role.company, Role.owner, Role.manager):
        if ticket.company_id != user.company_id:
            raise HTTPException(status_code=403, detail="You don't have permission to view this ticket.")
    elif user.role == Role.admin:
        raise HTTPException(status_code=403, detail="Admin cannot view company tickets.")
    
    # Return JSON response for API calls
    return {
        "id": ticket.id,
        "title": ticket.title,
        "description": ticket.description,
        "ticket_type": ticket.ticket_type.value,
        "priority": ticket.priority.value,
        "status": ticket.status.value,
        "created_at": ticket.created_at.isoformat() if ticket.created_at else None,
        "resolved_at": ticket.resolved_at.isoformat() if ticket.resolved_at else None,
        "resolution_notes": ticket.resolution_notes or "",
        "created_by_user": {"email": ticket.created_by.email} if ticket.created_by else None,
        "assigned_to_user": {"email": ticket.assigned_to.email} if ticket.assigned_to else None,
        "asset_id": ticket.asset_id,
    }


@app.post("/tickets/{ticket_id}/resolve")
def tickets_resolve(
    ticket_id: int,
    remarks: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Resolve a ticket with remarks - role-based access"""
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found.")
    
    # Permission check - only managers/owners/company can resolve tickets
    if user.role not in (Role.manager, Role.owner, Role.company):
        raise HTTPException(status_code=403, detail="You don't have permission to resolve tickets.")
    
    # Must be in same company
    if ticket.company_id != user.company_id:
        raise HTTPException(status_code=403, detail="You don't have permission to resolve this ticket.")
    
    # Update ticket status to resolved
    ticket.status = TicketStatus.resolved
    ticket.resolved_at = datetime.utcnow()
    ticket.resolution_notes = remarks.strip() if remarks else ""
    
    db.add(ticket)
    db.commit()
    
    return {"success": True, "ticket_id": ticket.id}


@app.post("/tickets/{ticket_id}/status")
def tickets_update_status(
    ticket_id: int,
    status: TicketStatus = Form(...),
    resolution_notes: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found.")
    
    # Permission check - only manager/owner/company/admin can update status
    if user.role not in (Role.manager, Role.owner, Role.company, Role.admin):
        raise HTTPException(status_code=403, detail="You don't have permission to update this ticket.")
    
    # Admin can update any ticket, others only their company's tickets
    if user.role != Role.admin and ticket.company_id != user.company_id:
        raise HTTPException(status_code=403, detail="You don't have permission to update this ticket.")
    
    ticket.status = status
    if status == TicketStatus.resolved:
        ticket.resolved_at = datetime.utcnow()
        ticket.resolution_notes = resolution_notes
    
    db.add(ticket)
    db.commit()
    
    return RedirectResponse("/tickets", status_code=303)


@app.post("/tickets/{ticket_id}/assign")
def tickets_assign(
    ticket_id: int,
    assign_to_user_id: int = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    ticket = db.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found.")
    
    # Permission check
    if user.role not in (Role.manager, Role.owner, Role.company, Role.admin):
        raise HTTPException(status_code=403, detail="You don't have permission to assign tickets.")
    
    if user.role != Role.admin and ticket.company_id != user.company_id:
        raise HTTPException(status_code=403, detail="You don't have permission to assign this ticket.")
    
    # Verify assignee exists and is in same company
    assignee = db.get(User, assign_to_user_id)
    if not assignee or assignee.company_id != ticket.company_id:
        raise HTTPException(status_code=400, detail="Invalid user to assign.")
    
    ticket.assigned_to_user_id = assign_to_user_id
    db.add(ticket)
    db.commit()
    
    return RedirectResponse("/tickets", status_code=303)


# --- Assets ---
@app.get("/assets", response_class=HTMLResponse)
def assets_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    search_term = (request.query_params.get("search") or "").strip()
    selected_category = (request.query_params.get("category") or "").strip()

    if user.role == Role.admin:
        assigned_asset_name = request.query_params.get("assigned_asset_name")
        return _render(
            request,
            "assets.html",
            "Assets",
            user,
            assets=[],
            grouped_assets=[],
            admin_view=True,
            assigned_asset_name=assigned_asset_name,
            search_term=search_term,
            selected_category=selected_category,
            category_options=[],
        )
    if not user.company_id:
        raise HTTPException(status_code=400)
    if user.role == Role.user:
        visible_assets = db.scalars(
            select(Asset)
            .where(
                Asset.company_id == user.company_id,
                Asset.assigned_to_user_id == user.id,
            )
            .options(selectinload(Asset.assigned_to))
            .order_by(Asset.created_at.desc())
        ).all()
        assigned_asset_name = request.query_params.get("assigned_asset_name")
        category_options = sorted(
            {((asset.category or "").strip() or "Uncategorized") for asset in visible_assets},
            key=lambda value: (value == "Uncategorized", value.lower()),
        )
        assets = _filter_assets(visible_assets, search_term, selected_category)
        return _render(
            request,
            "assets.html",
            "My Assets",
            user,
            assets=assets,
            grouped_assets=_group_assets_by_category(assets),
            admin_view=False,
            assigned_asset_name=assigned_asset_name,
            search_term=search_term,
            selected_category=selected_category,
            category_options=category_options,
        )

    visible_assets = db.scalars(
        select(Asset)
        .where(Asset.company_id == user.company_id)
        .options(selectinload(Asset.assigned_to))
        .order_by(Asset.created_at.desc())
    ).all()
    assignable_users = db.scalars(
        select(User)
        .where(User.company_id == user.company_id, User.is_active == True, User.role != Role.admin)  # noqa: E712
        .order_by(User.full_name, User.email)
    ).all()
    assigned_asset_name = request.query_params.get("assigned_asset_name")
    category_options = sorted(
        {((asset.category or "").strip() or "Uncategorized") for asset in visible_assets},
        key=lambda value: (value == "Uncategorized", value.lower()),
    )
    assets = _filter_assets(visible_assets, search_term, selected_category)
    return _render(
        request,
        "assets.html",
        "Assets",
        user,
        assets=assets,
        grouped_assets=_group_assets_by_category(assets),
        admin_view=False,
        assignable_users=assignable_users,
        assigned_asset_name=assigned_asset_name,
        search_term=search_term,
        selected_category=selected_category,
        category_options=category_options,
    )


@app.post("/assets")
def assets_create(
    asset_tag: str = Form(...),
    name: str = Form(...),
    category: str = Form(""),
    serial_number: str = Form(""),
    location: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
    a = Asset(
        company_id=user.company_id,
        asset_tag=asset_tag.strip().upper(),
        name=name.strip(),
        category=category.strip(),
        serial_number=serial_number.strip(),
        location=location.strip(),
        description=description.strip(),
        status=AssetStatus.active,
    )
    db.add(a)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="Asset tag already exists.")
    return RedirectResponse("/assets", status_code=303)


@app.get("/assets/{asset_id}", response_class=HTMLResponse)
def asset_detail_page(request: Request, asset_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
        
    asset = db.get(Asset, asset_id)
    if not asset or asset.company_id != user.company_id:
        raise HTTPException(status_code=404, detail="Asset not found")
    if user.role == Role.user and asset.assigned_to_user_id != user.id:
        raise HTTPException(status_code=403, detail="You can only view assets assigned to you.")
        
    movements = db.scalars(select(Movement).where(Movement.asset_id == asset_id).order_by(desc(Movement.created_at))).all()
    repairs = db.scalars(select(AssetRepairLog).where(AssetRepairLog.asset_id == asset_id).order_by(desc(AssetRepairLog.created_at))).all()
    assignable_users = db.scalars(
        select(User)
        .where(User.company_id == user.company_id, User.is_active == True, User.role != Role.admin)  # noqa: E712
        .order_by(User.full_name, User.email)
    ).all()
    
    return _render(
        request, 
        "asset_detail.html", 
        f"Asset - {asset.asset_tag}", 
        user, 
        asset=asset, 
        movements=movements, 
        repairs=repairs,
        assignable_users=assignable_users,
    )


@app.post("/assets/{asset_id}/edit")
def asset_edit(
    asset_id: int,
    name: str = Form(...),
    category: str = Form(""),
    serial_number: str = Form(""),
    location: str = Form(""),
    description: str = Form(""),
    status: AssetStatus = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
        
    asset = db.get(Asset, asset_id)
    if not asset or asset.company_id != user.company_id:
        raise HTTPException(status_code=404)
        
    asset.name = name.strip()
    asset.category = category.strip()
    asset.serial_number = serial_number.strip()
    asset.location = location.strip()
    asset.description = description.strip()
    asset.status = status
    
    db.add(asset)
    db.commit()
    return RedirectResponse(f"/assets/{asset_id}", status_code=303)


@app.post("/assets/{asset_id}/assign")
def asset_assign(
    asset_id: int,
    assigned_to_user_id: int = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)

    asset = db.get(Asset, asset_id)
    if not asset or asset.company_id != user.company_id:
        raise HTTPException(status_code=404)

    assignee = db.get(User, assigned_to_user_id)
    if not assignee or assignee.company_id != user.company_id or not assignee.is_active:
        raise HTTPException(status_code=400, detail="Invalid user selection.")
    if assignee.role == Role.admin:
        raise HTTPException(status_code=400, detail="Admin users cannot be assigned assets.")

    asset.assigned_to_user_id = assignee.id
    db.add(asset)
    db.commit()
    return RedirectResponse(f"/assets?assigned_asset_name={quote_plus(asset.name)}", status_code=303)


# --- Movements (incoming/outgoing) ---
@app.get("/movements", response_class=HTMLResponse)
def movements_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        return _render(request, "movements.html", "Movements", user, movements=[], assets=[], admin_view=True)
    if not user.company_id:
        raise HTTPException(status_code=400)

    movements = (
        db.scalars(
            select(Movement)
            .where(Movement.company_id == user.company_id)
            .order_by(desc(Movement.created_at))
            .limit(500)
        )
        .all()
    )
    assets = db.scalars(select(Asset).where(Asset.company_id == user.company_id).order_by(Asset.name)).all()
    return _render(request, "movements.html", "Movements", user, movements=movements, assets=assets, admin_view=False)


# --- Repairs ---
@app.get("/repairs", response_class=HTMLResponse)
def repairs_page(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        return _render(request, "repairs.html", "Repairs", user, repairs=[], assets=[], asset_by_id={}, admin_view=True, statuses=[s.value for s in RepairStatus])
    if not user.company_id:
        raise HTTPException(status_code=400)
    repairs = (
        db.scalars(
            select(AssetRepairLog)
            .where(AssetRepairLog.company_id == user.company_id)
            .order_by(desc(AssetRepairLog.created_at))
            .limit(500)
        )
        .all()
    )
    assets = db.scalars(select(Asset).where(Asset.company_id == user.company_id).order_by(Asset.name)).all()
    asset_by_id = {a.id: a for a in assets}
    return _render(
        request,
        "repairs.html",
        "Repairs",
        user,
        repairs=repairs,
        assets=assets,
        asset_by_id=asset_by_id,
        admin_view=False,
        statuses=[s.value for s in RepairStatus],
    )


@app.post("/repairs")
def repairs_create(
    asset_id: int = Form(...),
    status: RepairStatus = Form(RepairStatus.reported),
    vendor: str = Form(""),
    issue: str = Form(""),
    resolution: str = Form(""),
    cost: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager, Role.user):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
    asset = db.get(Asset, asset_id)
    if not asset or asset.company_id != user.company_id:
        raise HTTPException(status_code=404)
    r = AssetRepairLog(
        company_id=user.company_id,
        asset_id=asset_id,
        status=status,
        vendor=vendor.strip(),
        issue=issue.strip(),
        resolution=resolution.strip(),
        cost=cost.strip(),
        created_by_user_id=user.id,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    db.add(r)
    db.commit()
    return RedirectResponse("/repairs", status_code=303)


@app.post("/repairs/{repair_id}/edit")
def repairs_edit(
    repair_id: int,
    status: RepairStatus = Form(...),
    vendor: str = Form(""),
    issue: str = Form(""),
    resolution: str = Form(""),
    cost: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager, Role.user):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
    
    r = db.get(AssetRepairLog, repair_id)
    if not r or r.company_id != user.company_id:
        raise HTTPException(status_code=404)
        
    r.status = status
    r.vendor = vendor.strip()
    r.issue = issue.strip()
    r.resolution = resolution.strip()
    r.cost = cost.strip()
    r.updated_at = datetime.utcnow()
    
    db.add(r)
    db.commit()
    return RedirectResponse("/repairs", status_code=303)


@app.get("/export/repairs.xlsx")
def export_repairs(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
    repairs = (
        db.scalars(
            select(AssetRepairLog)
            .where(AssetRepairLog.company_id == user.company_id)
            .order_by(desc(AssetRepairLog.created_at))
        )
        .all()
    )
    assets = db.scalars(select(Asset).where(Asset.company_id == user.company_id)).all()
    asset_by_id = {a.id: a for a in assets}

    wb = Workbook()
    ws = wb.active
    ws.title = "Repairs"
    headers = ["created_at", "asset_tag", "asset_name", "status", "vendor", "cost", "issue", "resolution"]
    ws.append(headers)
    for r in repairs:
        a = asset_by_id.get(r.asset_id)
        ws.append(
            [
                r.created_at.isoformat(timespec="seconds"),
                a.asset_tag if a else "",
                a.name if a else "",
                r.status.value,
                r.vendor,
                r.cost,
                r.issue,
                r.resolution,
            ]
        )
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="repairs.xlsx"'},
    )


@app.post("/movements")
def movements_create(
    asset_id: int = Form(...),
    movement_type: MovementType = Form(...),
    quantity: int = Form(1),
    reference: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager, Role.user):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)

    asset = db.get(Asset, asset_id)
    if not asset or asset.company_id != user.company_id:
        raise HTTPException(status_code=404)

    m = Movement(
        company_id=user.company_id,
        asset_id=asset_id,
        movement_type=movement_type,
        quantity=max(1, int(quantity)),
        reference=reference.strip(),
        note=note.strip(),
        created_at=datetime.utcnow(),
        created_by_user_id=user.id,
    )
    db.add(m)
    db.commit()
    return RedirectResponse("/movements", status_code=303)


@app.post("/movements/{movement_id}/delete")
def movements_delete(
    movement_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role not in (Role.company, Role.owner, Role.manager):
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)
        
    m = db.get(Movement, movement_id)
    if not m or m.company_id != user.company_id:
        raise HTTPException(status_code=404)
        
    db.delete(m)
    db.commit()
    return RedirectResponse("/movements", status_code=303)


# --- Excel export ---
@app.get("/export/assets.xlsx")
def export_assets(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)

    assets = db.scalars(
        select(Asset).where(Asset.company_id == user.company_id).order_by(Asset.created_at.desc())
    ).all()

    wb = Workbook()
    ws = wb.active
    ws.title = "Assets"
    headers = ["asset_tag", "name", "category", "serial_number", "location", "status", "created_at"]
    ws.append(headers)
    for a in assets:
        ws.append(
            [
                a.asset_tag,
                a.name,
                a.category,
                a.serial_number,
                a.location,
                a.status.value,
                a.created_at.isoformat(timespec="seconds"),
            ]
        )
    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="assets.xlsx"'},
    )


@app.get("/export/movements.xlsx")
def export_movements(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if user.role == Role.admin:
        raise HTTPException(status_code=403)
    if not user.company_id:
        raise HTTPException(status_code=400)

    movements = (
        db.scalars(select(Movement).where(Movement.company_id == user.company_id).order_by(desc(Movement.created_at)))
        .all()
    )
    asset_by_id = {a.id: a for a in db.scalars(select(Asset).where(Asset.company_id == user.company_id)).all()}

    wb = Workbook()
    ws = wb.active
    ws.title = "Movements"
    headers = ["created_at", "movement_type", "quantity", "asset_tag", "asset_name", "reference", "note"]
    ws.append(headers)
    for m in movements:
        a = asset_by_id.get(m.asset_id)
        ws.append(
            [
                m.created_at.isoformat(timespec="seconds"),
                m.movement_type.value,
                m.quantity,
                a.asset_tag if a else "",
                a.name if a else "",
                m.reference,
                m.note,
            ]
        )

    bio = BytesIO()
    wb.save(bio)
    bio.seek(0)
    return StreamingResponse(
        bio,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="movements.xlsx"'},
    )



# --- Asset Requests ---

@app.post("/asset-requests/create")
def create_asset_request(
    reason: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """User creates an asset request"""
    if user.role != Role.user:
        raise HTTPException(status_code=403, detail="Only users can request assets")
    
    if not user.company_id:
        raise HTTPException(status_code=400, detail="User must belong to a company")
    
    # Create the request
    asset_request = AssetRequest(
        company_id=user.company_id,
        user_id=user.id,
        reason=reason,
        status=AssetRequestStatus.pending_manager
    )
    db.add(asset_request)
    db.commit()
    
    return RedirectResponse("/assets", status_code=303)


@app.post("/asset-requests/{request_id}/manager-approve")
def approve_asset_request_manager(
    request_id: int,
    approve: bool = Form(...),
    notes: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Manager reviews and approves/rejects asset request"""
    if user.role != Role.manager:
        raise HTTPException(status_code=403, detail="Only managers can approve requests")
    
    asset_request = db.get(AssetRequest, request_id)
    if not asset_request or asset_request.company_id != user.company_id:
        raise HTTPException(status_code=404, detail="Request not found")
    
    if asset_request.status != AssetRequestStatus.pending_manager:
        raise HTTPException(status_code=400, detail="Request is not pending manager approval")
    
    if approve:
        asset_request.manager_approved_by_id = user.id
        asset_request.manager_approved_at = datetime.utcnow()
        asset_request.manager_notes = notes
        asset_request.status = AssetRequestStatus.pending_owner
    else:
        asset_request.status = AssetRequestStatus.rejected
        asset_request.manager_notes = notes
    
    db.add(asset_request)
    db.commit()
    
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/asset-requests/{request_id}/owner-approve")
def approve_asset_request_owner(
    request_id: int,
    approve: bool = Form(...),
    notes: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Owner reviews and approves/rejects asset request"""
    if user.role != Role.owner:
        raise HTTPException(status_code=403, detail="Only owners can approve requests")
    
    asset_request = db.get(AssetRequest, request_id)
    if not asset_request or asset_request.company_id != user.company_id:
        raise HTTPException(status_code=404, detail="Request not found")
    
    if asset_request.status != AssetRequestStatus.pending_owner:
        raise HTTPException(status_code=400, detail="Request is not pending owner approval")
    
    if approve:
        asset_request.owner_approved_by_id = user.id
        asset_request.owner_approved_at = datetime.utcnow()
        asset_request.owner_notes = notes
        asset_request.status = AssetRequestStatus.pending_company_admin
    else:
        asset_request.status = AssetRequestStatus.rejected
        asset_request.owner_notes = notes
    
    db.add(asset_request)
    db.commit()
    
    return RedirectResponse("/dashboard", status_code=303)


@app.post("/asset-requests/{request_id}/assign-asset")
def assign_asset_to_request(
    request_id: int,
    asset_code: str = Form(...),
    asset_name: str = Form(...),
    serial_number: str = Form(...),
    location: str = Form(...),
    category: str = Form(""),
    description: str = Form(""),
    notes: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Company admin creates asset and assigns it to the request"""
    if user.role != Role.company:
        raise HTTPException(status_code=403, detail="Only company admins can assign assets")
    
    asset_request = db.get(AssetRequest, request_id)
    if not asset_request or asset_request.company_id != user.company_id:
        raise HTTPException(status_code=404, detail="Request not found")
    
    if asset_request.status != AssetRequestStatus.pending_company_admin:
        raise HTTPException(status_code=400, detail="Request is not pending company admin assignment")
    
    # Check if asset with this code already exists
    existing = db.scalar(
        select(Asset).where(
            (Asset.company_id == user.company_id) & 
            (Asset.asset_tag == asset_code)
        )
    )
    if existing:
        raise HTTPException(status_code=400, detail="Asset code already exists in this company")
    
    # Create the asset
    asset = Asset(
        company_id=user.company_id,
        assigned_to_user_id=asset_request.user_id,
        asset_tag=asset_code,
        name=asset_name,
        serial_number=serial_number,
        location=location,
        category=category,
        description=description,
    )
    db.add(asset)
    db.commit()
    
    # Update the request
    asset_request.asset_id = asset.id
    asset_request.status = AssetRequestStatus.assigned
    asset_request.company_admin_approved_by_id = user.id
    asset_request.company_admin_approved_at = datetime.utcnow()
    asset_request.company_admin_notes = notes
    
    db.add(asset_request)
    db.commit()
    
    return RedirectResponse("/dashboard", status_code=303)


@app.get("/asset-requests/{request_id}/status", response_class=JSONResponse)
def get_asset_request_status(
    request_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Get asset request status and approval timeline"""
    asset_request = db.get(AssetRequest, request_id)
    if not asset_request or (asset_request.user_id != user.id and asset_request.company_id != user.company_id):
        raise HTTPException(status_code=404, detail="Request not found")
    
    return {
        "id": asset_request.id,
        "status": asset_request.status.value,
        "reason": asset_request.reason,
        "created_at": asset_request.created_at.isoformat(),
        "manager_approved": asset_request.manager_approved_at is not None,
        "manager_approved_at": asset_request.manager_approved_at.isoformat() if asset_request.manager_approved_at else None,
        "owner_approved": asset_request.owner_approved_at is not None,
        "owner_approved_at": asset_request.owner_approved_at.isoformat() if asset_request.owner_approved_at else None,
        "company_admin_assigned": asset_request.company_admin_approved_at is not None,
        "company_admin_assigned_at": asset_request.company_admin_approved_at.isoformat() if asset_request.company_admin_approved_at else None,
        "asset_id": asset_request.asset_id,
    }
