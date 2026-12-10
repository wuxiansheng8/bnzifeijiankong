import bcrypt
import jwt
from datetime import datetime, timedelta
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.backends import default_backend
import os
import secrets


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify bcrypt password"""
    return bcrypt.checkpw(plain_password.encode(), hashed_password.encode())


def hash_password(password: str) -> str:
    """Generate bcrypt hash for password"""
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def create_jwt_token(username: str, secret: str, expires_minutes: int = 10080) -> str:
    """Generate JWT token (default 7 days)"""
    expire = datetime.utcnow() + timedelta(minutes=expires_minutes)
    payload = {
        "sub": username,
        "exp": expire,
        "iat": datetime.utcnow()
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def verify_jwt_token(token: str, secret: str) -> dict | None:
    """Verify and decode JWT token"""
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
        return payload
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return None


class AESCipher:
    """AES-256-GCM encryption wrapper for sensitive data"""
    
    def __init__(self, key_path: str):
        """Load master key from file"""
        if not os.path.exists(key_path):
            raise FileNotFoundError(f"Master key not found at {key_path}")
        
        with open(key_path, "rb") as f:
            self.key = f.read()
        
        if len(self.key) != 32:
            raise ValueError("Master key must be exactly 32 bytes")
        
        self.aesgcm = AESGCM(self.key)
    
    def encrypt(self, plaintext: str) -> tuple[bytes, bytes]:
        """
        Encrypt plaintext and return (ciphertext, nonce)
        """
        nonce = secrets.token_bytes(12)  # 96-bit nonce for GCM
        ciphertext = self.aesgcm.encrypt(nonce, plaintext.encode(), None)
        return ciphertext, nonce
    
    def decrypt(self, ciphertext: bytes, nonce: bytes) -> str:
        """
        Decrypt ciphertext with nonce
        """
        plaintext_bytes = self.aesgcm.decrypt(nonce, ciphertext, None)
        return plaintext_bytes.decode()


def mask_api_key(api_key: str) -> str:
    """
    Generate masked display for API key: AbCd...Xy12
    """
    if len(api_key) < 8:
        return "****"
    return f"{api_key[:4]}...{api_key[-4:]}"
