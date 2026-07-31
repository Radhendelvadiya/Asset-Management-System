# Role-Based Access Control - Fix Summary

## ✅ What Was Fixed

### 1. **Company Deletion Flow** (CRITICAL)

**Problem**: When Admin deleted a company, it was doing a soft-delete (just deactivating) leaving orphaned data.

**Solution**: Implemented **hard delete** with cascade deletes at database level:

```
Admin clicks DELETE on Company
    ↓
Company is PERMANENTLY DELETED from database
    ├─ All Users in company → DELETED
    ├─ All Assets in company → DELETED
    │   ├─ All Movements for those assets → DELETED
    │   └─ All Repairs for those assets → DELETED
    └─ User references in movements/repairs → SET TO NULL (audit trail preserved)
```

### 2. **Database Schema Updates**

**Foreign Key Changes:**
```
Company → User         : CASCADE DELETE
Company → Asset        : CASCADE DELETE
Asset → Movement       : CASCADE DELETE (via relationship)
Asset → Repair         : CASCADE DELETE (via relationship)
Movement → User        : SET NULL (preserve audit trail)
Repair → User          : SET NULL (preserve audit trail)
```

**Relationship Updates:**
```python
# Company model - now cascades to users/assets
users: relationship(cascade="all, delete-orphan")
assets: relationship(cascade="all, delete-orphan")

# All foreign keys - use ondelete="CASCADE" or "SET NULL"
company_id: ForeignKey("companies.id", ondelete="CASCADE")
```

---

## 📋 ROLE HIERARCHY (Unchanged - Now Properly Enforced)

```
PLATFORM LEVEL
├─ Admin (role: "admin", company_id: NULL)
│  └─ Can: Manage all companies, manage all users
│
COMPANY LEVEL (company_id = specific company)
├─ Company Admin (role: "company")
│  ├─ Can: Create/delete users, manage assets, movements, repairs
│  └─ Can create: Owner, Manager, User roles
│
├─ Owner (role: "owner")
│  ├─ Can: Create/delete users, manage assets, movements, repairs
│  └─ Can create: Manager, User roles
│
├─ Manager (role: "manager")
│  ├─ Can: Create assets, movements, repairs (not user management)
│  └─ Can: Edit repairs, delete movements
│
└─ User (role: "user")
   ├─ Can: Create movements, create/edit repairs
   └─ Cannot: Create/edit assets, delete movements, manage users
```

---

## 🔄 ROLE PERMISSION MATRIX (After Fix)

| Permission | Admin | Company | Owner | Manager | User |
|-----------|:---:|:---:|:---:|:---:|:---:|
| **Company Management** | | | | | |
| View Companies | ✓ | ✗ | ✗ | ✗ | ✗ |
| Create Company | ✓ | ✗ | ✗ | ✗ | ✗ |
| **Delete Company** (HARD) | ✓ | ✗ | ✗ | ✗ | ✗ |
| **User Management** | | | | | |
| View Users | ✓ | ✓* | ✓* | ✗ | ✗ |
| Create User | ✓ | ✓** | ✓** | ✗ | ✗ |
| Delete User | ✓ | ✓** | ✓** | ✗ | ✗ |
| **Asset Management** | | | | | |
| View Assets | ✓ (403) | ✓ | ✓ | ✓ | ✓ |
| Create Asset | ✗ | ✓ | ✓ | ✓ | ✗ |
| Edit Asset | ✗ | ✓ | ✓ | ✓ | ✗ |
| **Movements** | | | | | |
| Create Movement | ✗ | ✓ | ✓ | ✓ | ✓ |
| Delete Movement | ✗ | ✓ | ✓ | ✓ | ✗ |
| **Repairs** | | | | | |
| Create Repair | ✗ | ✓ | ✓ | ✓ | ✓ |
| Edit Repair | ✗ | ✓ | ✓ | ✓ | ✓ |

*Company-scoped only | **Lower roles in same company only

---

## 🔐 Data Isolation Rules

### Company Isolation
```python
# All non-admin users see only their company's data
WHERE company_id = current_user.company_id
```

### Admin Isolation
- **Companies**: Can manage all companies (admin-only)
- **Users**: Can view all users (admin-only)
- **Assets**: Gets empty list (403 on details) - isolated from company operations
- **Movements/Repairs**: Cannot access (403) - admin-only area for company management

---

## 🚀 How to Apply Changes

### Option 1: Quick Migration (Recommended)
```bash
cd "c:\Users\admin\Documents\Python software dev\Virtual Assistent"

# Run migration script
python migrate_db.py

# Type 'yes' when prompted to proceed
```

This will:
1. ✓ Backup your current database
2. ✓ Drop old tables
3. ✓ Create new tables with CASCADE DELETE rules
4. ✓ Create default admin user
5. ✓ You're ready to use the app

### Option 2: Manual Migration
```bash
# Delete the old database (backup first!)
del asset_manager.db

# Start the app - it will recreate the database automatically
python -m uvicorn app.main:app --reload
```

---

## ⚠️ What Changed in Detail

### models.py
- ✓ Company relationships now cascade delete users and assets
- ✓ All foreign keys have explicit `ondelete` rules
- ✓ Movement/Repair creation_by_user references use `SET NULL` (audit trail preserved)

### main.py
- ✓ `/companies/{id}/delete` route now does hard delete instead of soft delete
- ✓ Removed soft-delete logic (no more `is_active` flag check for companies)

### templates/companies.html
- ✓ Updated delete confirmation message to warn about permanent deletion
- ✓ Shows clear warning about all data being removed

---

## 📊 Data Deletion Flow Examples

### Example 1: Delete Company "ACME Corp"
```
BEFORE:
├─ Company: ACME Corp (id: 5)
│  ├─ User: john@acme (role: company)
│  ├─ User: mary@acme (role: manager)
│  ├─ Asset: LAPTOP-001
│  │  ├─ Movement: Received from supplier
│  │  └─ Repair: Replaced hard drive
│  └─ Asset: PRINTER-001
│
ACTION: Admin clicks DELETE on ACME Corp → Confirms warning
│
AFTER:
├─ (Company: ACME Corp is GONE)
├─ (All ACME users are GONE)
├─ (All ACME assets are GONE)
└─ (All movements and repairs are GONE)

Database Impact: All referenced rows cascade deleted
```

### Example 2: Delete User (Still Soft-Delete)
```
BEFORE:
├─ User: john@acme (is_active: true)
├─ Movement: Created by john
└─ Repair: Created by john
│
ACTION: Company Admin deletes john
│
AFTER (Soft Delete):
├─ User: john@acme (is_active: false) ← Still in DB, just inactive
├─ Movement: Created by john (created_by_user_id: 123) ← Audit trail preserved
└─ Repair: Created by john (created_by_user_id: 123) ← Audit trail preserved

Database Impact: User row deactivated, references preserved
```

---

## ✨ Benefits of This Fix

1. **Data Integrity**: No orphaned data left when company is deleted
2. **Clean Database**: Companies completely removed, not cluttering the database
3. **Audit Trail**: User references in movements/repairs preserved for compliance
4. **Clear Intent**: Explicit `CASCADE DELETE` rules documented in code
5. **Prevents Confusion**: Users won't see "deleted" companies in lists anymore

---

## 🔍 Testing the Fix

After migration, test these flows:

```
1. Create a test company: "Test Corp"
2. Create test users: 1 Company Admin, 1 Manager, 1 User
3. Create test assets: 2 assets with movements and repairs
4. Delete the test company
   ✓ Company disappears from list
   ✓ All users removed
   ✓ All assets removed
   ✓ All movements removed
   ✓ All repairs removed
   ✓ Database is clean
```

---

## 📚 Next Steps

This fix completes:
- ✅ Company deletion flow
- ❌ Still TODO: Security fixes (CSRF, rate limiting, session secrets)
- ❌ Still TODO: Audit logging for compliance
- ❌ Still TODO: Role-based decorators cleanup
- ❌ Still TODO: Admin asset access clarification

See `rbac-analysis.md` for remaining issues.
