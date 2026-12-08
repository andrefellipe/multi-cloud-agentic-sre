"""AgentSession, skeleton form (W3): the hosted agent's code (LC6).

- :mod:`agents.session.session`: accepts a start, then makes the read and the end
  write (PD-2, BR4.4, BR5.7);
- :mod:`agents.session.settings`: what the hosted agent is wired to;
- :mod:`agents.session.app`: the Responses host, in background mode, and the
  wiring of the session to Foundry, the tool gateway and the incident store;
- :mod:`agents.session.main`: the container's entry module.

The session's metrics go through :class:`agents.telemetry.Telemetry`, as the
function apps' do.
"""
