from fastapi import APIRouter, Request, Depends, Form, status, HTTPException, Response, Cookie
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse, HTMLResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from database import get_db
from models import User
from auth import hash_password, verify_password
import pyotp
import qrcode
import io
import base64
from datetime import datetime, timedelta
from jose import JWTError, jwt
import os
from fastapi_mail import ConnectionConfig, FastMail, MessageSchema, MessageType
import secrets
from urllib.parse import quote
import logging
import uuid

# Email Configuration
conf = ConnectionConfig(
    MAIL_USERNAME=os.getenv("MAIL_USERNAME"),
    MAIL_PASSWORD=os.getenv("MAIL_PASSWORD"),
    MAIL_FROM=os.getenv("MAIL_FROM"),
    MAIL_PORT=int(os.getenv("MAIL_PORT", 587)),
    MAIL_SERVER=os.getenv("MAIL_SERVER"),
    MAIL_STARTTLS=os.getenv("MAIL_STARTTLS", 'True').lower() in ('true', '1', 't'),
    MAIL_SSL_TLS=os.getenv("MAIL_SSL_TLS", 'False').lower() in ('true', '1', 't'),
    USE_CREDENTIALS=True,
    VALIDATE_CERTS=True
)

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30

router = APIRouter()
templates = Jinja2Templates(directory="templates")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

def create_guest_access_token(guest_id: str):
    to_encode = {"sub": guest_id, "guest": True}
    expire = datetime.utcnow() + timedelta(days=1) # Guest token valid for 1 day
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

async def get_current_user(token: str = Cookie(None), db: AsyncSession = Depends(get_db)):
    if token is None:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        is_guest: bool = payload.get("guest", False)

        if username is None:
            return None
        
        if is_guest:
            # Return a dict for guest user, not SQLAlchemy model
            return {"username": username, "is_guest": True}

    except JWTError:
        return None
    
    user = await db.scalar(select(User).where(User.username == username))
    return user

@router.post("/guest/login")
async def guest_login(response: Response):
    guest_id = f"guest_{uuid.uuid4()}"
    access_token = create_guest_access_token(guest_id)
    response.set_cookie(key="token", value=access_token, httponly=True)
    return {"message": "Guest login successful", "guest_id": guest_id}

@router.get("/register")
async def get_register_form(request: Request):
    return templates.TemplateResponse("main/register.html", {"request": request})


@router.post("/register")
async def register_user(
    request: Request,
    username: str = Form(...),
    email: str = Form(...),
    password: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    logger.info(f"Register attempt: {username}, {email}")

    # ✅ เช็ค user/email ซ้ำ
    stmt = select(User).where((User.username == username) | (User.email == email))
    existing_user = await db.scalar(stmt)

    if existing_user:
        logger.warning("Username or email already exists.")
        return templates.TemplateResponse(
            "main/register.html",
            {"request": request, "error": "Username or email already registered."},
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    try:
        # ✅ สร้าง user ใหม่
        hashed_pwd = hash_password(password)
        new_user = User(username=username, email=email, hashed_password=hashed_pwd)

        db.add(new_user)
        await db.commit()
        await db.refresh(new_user)

        logger.info(f"User created with ID: {new_user.id}")

        return RedirectResponse(
            url="/login?message=Registration+successful!",
            status_code=status.HTTP_303_SEE_OTHER,
        )

    except Exception as e:
        await db.rollback()
        logger.error(f"Register error: {e}", exc_info=True)
        return templates.TemplateResponse(
            "main/register.html",
            {"request": request, "error": "Internal error occurred."},
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
    
@router.get("/login")
async def get_login_form(request: Request):
    return templates.TemplateResponse("main/login.html", {"request": request})



@router.post("/login")
async def login_user(request: Request, response: Response, username: str = Form(...), password: str = Form(...), db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(User).where(User.username == username))
    if not user or not verify_password(password, user.hashed_password):
        return templates.TemplateResponse("main/login.html", {
            "request": request,
            "error": "Incorrect username or password"
        }, status_code=status.HTTP_401_UNAUTHORIZED)

    if user.is_google_2fa_enabled:
        response = RedirectResponse(url="/2fa/verify", status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(key="2fa_user", value=username, httponly=True)
        return response
    else:
        access_token = create_access_token(data={"sub": user.username})
        response = RedirectResponse(url="/login-success", status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(key="token", value=access_token, httponly=True)
        return response

@router.get("/login-success")
def login_success(request: Request):
    return templates.TemplateResponse("main/login-success.html", {"request": request})

@router.get("/profile")
async def get_profile_page(request: Request, user: User = Depends(get_current_user)):
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse("main/profile.html", {"request": request, "user": user})

@router.get("/2fa/setup")
async def get_2fa_setup_page(request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    secret = pyotp.random_base32()
    user.google_2fa_secret = secret
    await db.commit()

    otp_uri = pyotp.totp.TOTP(secret).provisioning_uri(name=user.email, issuer_name="YourAppName")
    
    img = qrcode.make(otp_uri)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    qr_code_b64 = base64.b64encode(buf.getvalue()).decode('utf-8')

    return templates.TemplateResponse("main/2fa_setup.html", {"request": request, "qr_code": qr_code_b64, "secret_key": secret, "user": user})

@router.post("/2fa/setup")
async def setup_2fa(request: Request, response: Response, otp: str = Form(...), user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user or not user.google_2fa_secret:
        return templates.TemplateResponse("main/2fa_setup.html", {"request": request, "error": "2FA not set up"}, status_code=400)

    totp = pyotp.TOTP(user.google_2fa_secret)
    if totp.verify(otp):
        user.is_google_2fa_enabled = True
        await db.commit()
        message = quote("2FA has been successfully enabled!")
        return RedirectResponse(url=f"/profile?message={message}&type=success", status_code=status.HTTP_303_SEE_OTHER)
    else:
        return templates.TemplateResponse("main/2fa_setup.html", {"request": request, "error": "Invalid OTP"}, status_code=400)

@router.post("/2fa/disable")
async def disable_2fa(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    user.is_google_2fa_enabled = False
    user.google_2fa_secret = None
    await db.commit()
    message = quote("2FA has been successfully disabled.")
    return RedirectResponse(url=f"/profile?message={message}&type=warning", status_code=status.HTTP_303_SEE_OTHER)

@router.get("/2fa/verify")
async def get_2fa_verify_page(request: Request, username: str = Cookie(None, alias="2fa_user")):
    if not username:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse("main/2fa_verify.html", {"request": request, "username": username})

@router.post("/2fa/verify")
async def verify_2fa(response: Response, request: Request, otp: str = Form(...), username: str = Cookie(None, alias="2fa_user"), db: AsyncSession = Depends(get_db)):
    if not username:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    user = await db.scalar(select(User).where(User.username == username))
    if not user or not user.is_google_2fa_enabled or not user.google_2fa_secret:
        return templates.TemplateResponse("main/2fa_verify.html", {
            "request": request,
            "username": username,
            "error": "2FA is not properly configured for your account."
        })

    totp = pyotp.TOTP(user.google_2fa_secret)
    if totp.verify(otp):
        access_token = create_access_token(data={"sub": user.username})
        response = RedirectResponse(url="/login-success", status_code=status.HTTP_303_SEE_OTHER)
        response.set_cookie(key="token", value=access_token, httponly=True)
        response.delete_cookie("2fa_user")
        return response
    else:
        return templates.TemplateResponse("main/2fa_verify.html", {
            "request": request,
            "username": username,
            "error": "Invalid OTP. Please try again."
        })

@router.post("/logout")
async def logout(response: Response):
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie("token")
    return response

@router.get("/forgot-password")
async def forgot_password_form(request: Request):
    return templates.TemplateResponse("main/forgot_password.html", {"request": request})

@router.post("/forgot-password")
async def forgot_password(request: Request, email: str = Form(...), db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(User).where(User.email == email))
    if user:
        token = secrets.token_urlsafe(32)
        user.reset_password_token = token
        user.reset_password_token_expires = datetime.utcnow() + timedelta(hours=1)
        await db.commit()

        reset_link = request.url_for('reset_password_form', token=token)
        
        message = MessageSchema(
            subject="Password Reset Request",
            recipients=[user.email],
            body=f"Please use the following link to reset your password: {reset_link}",
            subtype=MessageType.html
        )
        
        fm = FastMail(conf)
        await fm.send_message(message)

    return templates.TemplateResponse("main/forgot_password.html", {"request": request, "message": "If an account with that email exists, a password reset link has been sent."})

@router.get("/reset-password/{token}")
async def reset_password_form(request: Request, token: str, db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(User).where(User.reset_password_token == token))
    if not user or user.reset_password_token_expires < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Invalid or expired token")
    return templates.TemplateResponse("main/reset_password.html", {"request": request, "token": token})

@router.post("/reset-password")
async def reset_password(request: Request, token: str = Form(...), password: str = Form(...), db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(User).where(User.reset_password_token == token))
    if not user or user.reset_password_token_expires < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Invalid or expired token")

    user.hashed_password = hash_password(password)
    user.reset_password_token = None
    user.reset_password_token_expires = None
    await db.commit()
    
    return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

@router.get("/change-password")
async def change_password_form(request: Request, user: User = Depends(get_current_user)):
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse("main/change_password.html", {"request": request})

@router.post("/change-password")
async def change_password(request: Request, current_password: str = Form(...), new_password: str = Form(...), user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    if not user:
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)

    if not verify_password(current_password, user.hashed_password):
        return templates.TemplateResponse("main/change_password.html", {"request": request, "error": "Incorrect current password"})

    user.hashed_password = hash_password(new_password)
    await db.commit()
    
    message = quote("Password changed successfully!")
    return RedirectResponse(url=f"/profile?message={message}&type=success", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/auth/facebook")
async def auth_facebook(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    data = await request.json()
    access_token = data.get('accessToken')

    if not access_token:
        raise HTTPException(status_code=400, detail="Access token not provided")

    # Verify the access token with Facebook
    app_id = os.getenv("FACEBOOK_APP_ID")
    app_secret = os.getenv("FACEBOOK_APP_SECRET")
    
    # Step 1: Exchange short-lived token for a long-lived one (optional but recommended)
    # For simplicity, we'll directly use the provided token. In production, you should exchange it.

    # Step 2: Get user info from Facebook
    try:
        import requests
        user_info_url = f"https://graph.facebook.com/me?fields=id,name,email&access_token={access_token}"
        fb_response = requests.get(user_info_url)
        fb_response.raise_for_status() # Raise an exception for bad status codes
        user_info = fb_response.json()
    except requests.exceptions.RequestException as e:
        raise HTTPException(status_code=400, detail=f"Invalid Facebook token: {e}")

    facebook_id = user_info.get("id")
    email = user_info.get("email")
    username = user_info.get("name") # Or generate a unique username

    if not facebook_id:
        raise HTTPException(status_code=400, detail="Could not retrieve Facebook ID")

    # Check if user exists
    user = await db.scalar(select(User).where(User.facebook_id == facebook_id))

    if not user:
        # If user doesn't exist, check if the email is already in use
        if email:
            existing_user = await db.scalar(select(User).where(User.email == email))
            if existing_user:
                # Link account if email exists
                existing_user.facebook_id = facebook_id
                user = existing_user
            else:
                # Create a new user
                new_user = User(
                    facebook_id=facebook_id,
                    email=email,
                    username=f"fb_{facebook_id}", # Create a unique username
                    hashed_password="" # No password for social logins
                )
                db.add(new_user)
                user = new_user
        else:
            # If no email, create user with facebook_id
            new_user = User(
                facebook_id=facebook_id,
                username=f"fb_{facebook_id}",
                hashed_password=""
            )
            db.add(new_user)
            user = new_user
        
        await db.commit()
        await db.refresh(user)

    # Create access token and log the user in
    jwt_token = create_access_token(data={"sub": user.username})
    response = Response(content='{"status": "success"}', media_type="application/json")
    response.set_cookie(key="token", value=jwt_token, httponly=True)
    return response

