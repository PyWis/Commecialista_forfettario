"""Modalità demo pubblica: accessi pronti senza 2FA e azioni sugli account bloccate."""
from app import create_app, demo
from app.estensioni import db
from app.models import Utente


def test_demo_login_senza_2fa_e_blocchi(tmp_path):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path/'d.db'}",
                      "WTF_CSRF_ENABLED": False, "SECRET_KEY": "x" * 40, "DEMO": True,
                      "UPLOAD_DIR": str(tmp_path), "SESSION_COOKIE_SECURE": False,
                      "REMEMBER_COOKIE_SECURE": False, "BASE_URL": "https://demo.test"})
    runner = app.test_cli_runner()
    with app.app_context():
        db.create_all()
    assert "Creati" in runner.invoke(args=["dati-demo", "--clienti", "2"]).output
    assert "Accessi demo pronti" in runner.invoke(args=["demo-prepara"]).output
    c = app.test_client()
    assert demo.STUDIO_EMAIL in c.get("/login").get_data(as_text=True)
    r = c.post("/login", data={"email": demo.STUDIO_EMAIL, "password": demo.password_demo()})
    assert r.status_code == 302 and "attiva-2fa" not in r.headers["Location"]
    assert c.get("/studio/").status_code == 200
    # il cambio password è bloccato
    c.post("/account", data={"attuale": demo.password_demo(), "password": "NuovaPassword-123!", "conferma": "NuovaPassword-123!"})
    with app.app_context():
        u = db.session.query(Utente).filter_by(email=demo.STUDIO_EMAIL).one()
        from app.sicurezza import verifica_password
        assert verifica_password(u, demo.password_demo())
    c.post("/logout")
    r = c.post("/login", data={"email": demo.CLIENTE_EMAIL, "password": demo.password_demo()})
    assert r.status_code == 302


def test_senza_demo_niente_comandi(app):
    assert "demo-prepara" not in app.cli.list_commands(None)
