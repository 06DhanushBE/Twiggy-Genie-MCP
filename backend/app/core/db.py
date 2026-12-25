"""Supabase client. Uses the server-side secret key, so it must never reach a browser."""
import functools
import time

import httpx
from postgrest._sync import request_builder as rb
from supabase import Client, create_client

from app.core.config import SUPABASE_KEY, SUPABASE_URL

db: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# The client keeps HTTP/2 connections open; Supabase sometimes closes an idle one just as a request is sent, which
# surfaces as "Server disconnected". Those requests never reached the database, so retrying them is safe.
_RETRYABLE = (httpx.RemoteProtocolError, httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.PoolTimeout)


def _retry(execute):
    @functools.wraps(execute)
    def wrapper(*args, **kwargs):
        for attempt in range(3):
            try:
                return execute(*args, **kwargs)
            except _RETRYABLE:
                if attempt == 2:
                    raise
                time.sleep(0.2 * (attempt + 1))
    return wrapper


for _builder in (rb.SyncQueryRequestBuilder, rb.SyncSingleRequestBuilder, rb.SyncMaybeSingleRequestBuilder):
    _builder.execute = _retry(_builder.execute)
