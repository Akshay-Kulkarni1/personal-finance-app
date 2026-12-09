"""Opt-in, local-only Spinwheel simulator.

This module never makes an HTTP request or sends an SMS. Its responses follow
only the fields consumed by Ahead's own normalization code, not a claim to be
a complete or authoritative Spinwheel API simulator.
"""
from datetime import date, timedelta
import re
import uuid

from fastapi import HTTPException

TEST_CODE = "000000"
TEST_PHONE = "+15555550123"  # Synthetic input; no message is sent.
TEST_DOB = "1990-01-01"


def _profile():
    due = (date.today() + timedelta(days=14)).isoformat()
    statement = date.today().isoformat()
    return {"data": {
        "creditCards": [{
            "creditCardId": "ahead-mock-card-1",
            "displayName": "Ahead Mock Credit Card",
            "creditor": {"name": "Ahead Mock Bank"},
            "balanceDetails": {"outstandingBalance": 1245.99},
            "statementSummary": {"minimumPaymentAmount": 45.67,
                                 "dueDate": due, "statementDate": statement},
        }],
        "autoLoans": [{
            "autoLoanId": "ahead-mock-auto-1",
            "displayName": "Ahead Mock Auto Loan",
            "creditor": {"name": "Ahead Mock Lender"},
            "balanceDetails": {"outstandingBalance": 9200},
            "statementSummary": {"minimumPaymentAmount": 210.25,
                                 "dueDate": due, "statementDate": statement},
        }],
        "studentLoans": [{
            "studentLoanId": "ahead-mock-incomplete-1",
            "displayName": "Ahead Mock Loan (incomplete)",
            "creditor": {"name": "Ahead Mock Lender"},
            "balanceDetails": {"outstandingBalance": 5300},
            "statementSummary": {"dueDate": due},
        }],
    }}


def respond(method, path, data=None, params=None):
    """Handle exactly the paths used by the existing Spinwheel adapter."""
    if method == "POST" and path == "/users/connect/sms":
        return {"data": {"userId": "mock-" + uuid.uuid4().hex}}

    if method == "GET" and path == "/users":
        requested = (params or {}).get("userId", "")
        if isinstance(requested, str) and re.fullmatch(r"mock-[a-f0-9]{32}", requested):
            return _profile()
        raise HTTPException(409, "This connection cannot be used in Spinwheel mock mode")

    match = re.fullmatch(r"/users/(mock-[a-f0-9]{32})(?:/(.*))?", path)
    if not match:
        raise HTTPException(409, "This connection cannot be used in Spinwheel mock mode")
    user_path = match.group(2)
    if method == "POST" and user_path == "connect/sms/verify":
        if not isinstance(data, dict) or data.get("code") != TEST_CODE:
            raise HTTPException(422, "Incorrect mock code. Enter 000000 to continue")
        return {"verified": True}
    if method == "POST" and user_path == "debtProfile":
        return _profile()
    if method == "DELETE" and user_path is None:
        return {"deleted": True}
    raise HTTPException(404, "Unsupported mock operation")
