"""Sign-in without keys: the Azure Function's managed identity (or `az login` on a laptop).

Set AZURE_USE_IDENTITY=1 and leave the *_KEY settings out: Document Intelligence, Foundry, Blob storage and Graph
then get short-lived tokens from azure-identity. No key is copied, stored or rotated.
"""
from __future__ import annotations

import os

COGNITIVE = "https://cognitiveservices.azure.com/.default"
GRAPH = "https://graph.microsoft.com/.default"
_CRED = None


def use_identity() -> bool:
    return os.environ.get("AZURE_USE_IDENTITY", "").strip().lower() in ("1", "true", "yes")


def credential():
    global _CRED
    if _CRED is None:
        from azure.identity import DefaultAzureCredential
        _CRED = DefaultAzureCredential(exclude_interactive_browser_credential=True)
    return _CRED


def bearer(scope: str) -> str:
    return credential().get_token(scope).token
