"""The hosted agent's entry point (LC6): ``python -m agents.session.main`` in its container.

The container image (plan Step 33) starts this module. It serves the Responses
protocol on port 8088, or on the port in ``PORT`` (:func:`agents.session.app.serve`).
"""

from agents.session.app import serve

if __name__ == "__main__":
    serve()
