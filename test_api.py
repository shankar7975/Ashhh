import secrets
from fastapi import HTTPException
import database
import main


def test_auth_and_protected_flow():
    database.init_db()
    unique_email = f"ashhh_test_{secrets.token_hex(4)}@example.com"

    try:
        try:
            main.get_current_user(None)
            assert False, "Expected 401 for missing token"
        except HTTPException as exc:
            assert exc.status_code == 401

        reg = main.register_user(
            main.RegisterRequest(
                full_name="Test User",
                email=unique_email,
                phone="+91 9876543210",
                password="Password123",
                confirm_password="Password123",
            )
        )
        assert reg["user"]["email"] == unique_email
        assert "token" in reg

        try:
            main.register_user(
                main.RegisterRequest(
                    full_name="Test User",
                    email=unique_email,
                    phone="+91 9876543210",
                    password="Password123",
                    confirm_password="Password123",
                )
            )
            assert False, "Expected 409 for duplicate email"
        except HTTPException as exc:
            assert exc.status_code == 409

        user = main.get_current_user(f"Bearer {reg['token']}")
        dash = main.get_dashboard(user)
        assert dash["summary"]["today_consumption_kwh"] > 0

        main.logout_user(f"Bearer {reg['token']}")
        try:
            main.get_current_user(f"Bearer {reg['token']}")
            assert False, "Expected 401 after logout"
        except HTTPException as exc:
            assert exc.status_code == 401

        logged = main.login_user(
            main.LoginRequest(email=unique_email, password="Password123", remember_me=True)
        )
        assert logged["user"]["email"] == unique_email

        forgot = main.forgot_password(main.ForgotPasswordRequest(email=unique_email))
        assert forgot["code_issued"] is True
        code = forgot["demo_verification_code"]
        main.reset_password(
            main.ResetPasswordRequest(
                email=unique_email,
                code=code,
                new_password="NewPassword99",
                confirm_password="NewPassword99",
            )
        )

        logged2 = main.login_user(
            main.LoginRequest(email=unique_email, password="NewPassword99", remember_me=False)
        )
        assert logged2["user"]["email"] == unique_email
    finally:
        conn = database.get_connection()
        conn.execute("DELETE FROM users WHERE email = ?", (unique_email,))
        conn.commit()
        conn.close()
