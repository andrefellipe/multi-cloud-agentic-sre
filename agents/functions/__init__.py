"""The Azure Functions apps: the pipeline's four, and u3's lab stop job (Python v2 model).

Each folder is one function app: ``function_app.py`` declares its triggers and
``host.json`` holds its limits (SC-1, PD-3). The build puts the two files at the
root of the app's package, beside the ``agents`` package they import.

==========  =============================================  ======================
App         Triggers                                       Runs
==========  =============================================  ======================
intake      HTTP ``POST /api/alerts``                      the webhook (LC2a)
pipeline    Service Bus queue ``alerts``; timer, 5 min     consumer (LC2b), sweep (LC20)
starter     Service Bus queue ``session-starts``           session starter (LC5)
notifier    HTTP ``POST /api/notify``                      notifier (LC9)
labstop     timer, every hour on the hour                  the lab stop job (u3)
==========  =============================================  ======================

The starter is its own app because the Service Bus concurrency in ``host.json``
applies to a whole app, and the consumer's cap is 10 where the starter's is 5.

A function here only reads the trigger's input, calls the component, and maps the
result to what the host expects: an HTTP answer, or for a Service Bus message a
normal return (the host completes it) or an exception (the host abandons it).
"""
