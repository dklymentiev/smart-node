"""One set of trusted roots for every HTTP client of this process.

httpx reads the CA bundle from disk for each client it makes, about 10 ms of pure CPU, also
for a plain http call to a neighbour service. brin makes several clients per turn on its one
event loop: with 30 people that was three quarters of its CPU, and everybody waited."""
import os
import ssl

import certifi

# the same choice httpx makes for a client that is given nothing
TLS = (ssl.create_default_context(capath=os.environ["SSL_CERT_DIR"])
       if os.environ.get("SSL_CERT_DIR") and not os.environ.get("SSL_CERT_FILE")
       else ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or certifi.where()))
