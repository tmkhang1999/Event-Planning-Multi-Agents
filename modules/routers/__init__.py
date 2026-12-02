"""Routers are imported one by one in app.py, so a router whose dependency is down (MySQL, OpenAI)
does not stop the others from serving."""
