"""Le migrazioni devono creare uno schema utilizzabile (non solo coerente con i modelli)."""
import os

from flask_migrate import downgrade, upgrade

from app import create_app
from app.estensioni import db
from app.models import Studio


def test_migrazioni_da_zero_e_inserimento(tmp_path):
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'mig.db'}"
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": url, "SECRET_KEY": "k" * 48,
                      "BASE_URL": "https://forfe.test"})
    cartella = os.path.join(os.path.dirname(__file__), "..", "migrations")
    with app.app_context():
        db.drop_all()
        db.session.execute(db.text("DROP TABLE IF EXISTS alembic_version"))
        db.session.commit()
        upgrade(directory=cartella)
        s = Studio(nome="Prova")
        db.session.add(s)
        db.session.commit()
        assert s.creato is not None          # default del database (now) funzionante
        db.session.remove()
        downgrade(directory=cartella, revision="base")
