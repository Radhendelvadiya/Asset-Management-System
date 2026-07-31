# Asset Request Routes - to be integrated into main.py
# These routes handle the asset request workflow

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlalchemy import select, desc
from sqlalchemy.orm import Session

from .db import get_db
from .models import AssetRequest, AssetRequestStatus, User, Asset, Role
from datetime import datetime


# Create asset request (user requests asset)
async def create_asset_request(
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


# Manager approval
async def approve_asset_request_manager(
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


# Owner approval
async def approve_asset_request_owner(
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


# Company admin approval and asset assignment
async def assign_asset_to_request(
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
