"""Punto di ingresso WSGI (gunicorn wsgi:app) e per il comando `flask`."""
from app import create_app

app = create_app()
