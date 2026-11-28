"""No real charges. Replace the provider boundary only after verified webhook integration."""
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

@dataclass(frozen=True)
class Checkout:
    provider_reference: str
    amount: Decimal
    currency: str = 'INR'
    mode: str = 'sandbox'

class Gateway(Protocol):
    def create_checkout(self, *, invoice, key: str) -> Checkout: ...
    def verify_webhook(self, *, raw_body: bytes, signature: str) -> dict: ...

class SandboxGateway:
    def create_checkout(self, *, invoice, key):
        return Checkout(provider_reference=f'sandbox-{key}', amount=invoice.balance)
    def verify_webhook(self, *, raw_body, signature):
        raise NotImplementedError('Sandbox settlement is a local, authenticated action; no public webhook is accepted.')

class LiveGateway:
    def create_checkout(self, **kwargs):
        raise NotImplementedError('Live payments are not configured. Implement provider checkout and signed webhook verification.')
    def verify_webhook(self, **kwargs):
        raise NotImplementedError('Verify signature, replay protection, tenant/order mapping, INR currency and exact amount before settlement.')
