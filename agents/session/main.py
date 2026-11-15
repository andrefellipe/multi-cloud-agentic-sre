"""The agent runtime's entry point (LC6): ``main.py`` at the root of the runtime package.

``tools/build/package.py`` puts a copy of this file at the package's root, where
AgentCore Runtime starts it under OpenTelemetry's instrumentation:
``opentelemetry-instrument main.py`` (``infra/aws/permanent/session.tf``). From
the root, ``agents`` is importable as a package.
"""

from agents.session.app import serve

if __name__ == "__main__":
    serve()
