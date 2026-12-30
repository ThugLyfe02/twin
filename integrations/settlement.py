"""Compile a priced proposal and optionally create sandbox settlement resources."""

import argparse
import base64
import json
import os
import uuid
from decimal import Decimal
from urllib.parse import quote

import httpx

from twin.proposals import proposal
from twin.runtime import open_room
from twin.store import canonical


def plan(room, call, seats, months, prepaid):
    c = room.vault.detail(call)
    if not c["consent"] or c["outcome"] == "revoked":
        raise ValueError("A consented session is required")
    terms = room.knowledge.terms(seats)
    trade = next(
        (r for r in terms["rows"] if r["months"] == months and r["prepaid"] == prepaid),
        None,
    )
    if not trade:
        raise ValueError("Unsupported term")
    amount = Decimal(trade["annual"]) if prepaid else Decimal(trade["unit"]) * seats
    return {
        "call": call,
        "seats": seats,
        "term": trade,
        "currency": terms["currency"],
        "initial_installment_minor": int(amount * 100),
        "source": terms["source"],
        "pack": terms["pack"],
    }


def stage(room, doc, email, name, provider, client):
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, canonical([doc, email, name, provider])))
    saved = room.vault.job("settlement:" + key)
    if saved:
        return saved
    if provider == "stripe":
        secret = os.environ["STRIPE_TEST_SECRET"]
        if not secret.startswith(("sk_test_", "rk_test_")):
            raise ValueError("This internal adapter requires a Stripe test key")
        success = os.environ["TWIN_CHECKOUT_RETURN_URL"]
        response = client.post(
            "https://api.stripe.com/v1/checkout/sessions",
            headers={"Authorization": "Bearer " + secret, "Idempotency-Key": key},
            data={
                "mode": "payment",
                "success_url": success,
                "cancel_url": success,
                "customer_email": email,
                "line_items[0][quantity]": "1",
                "line_items[0][price_data][currency]": doc["currency"].lower(),
                "line_items[0][price_data][unit_amount]": str(
                    doc["initial_installment_minor"]
                ),
                "line_items[0][price_data][product_data][name]": "Initial subscription installment (test)",
                "payment_method_types[0]": "card",
                "payment_method_types[1]": "us_bank_account",
                "client_reference_id": doc["call"],
            },
        )
        response.raise_for_status()
        body = response.json()
        result = {"provider": "stripe test", "id": body["id"], "url": body["url"]}
    elif provider == "docusign":
        pdf = proposal(
            room,
            doc["call"],
            doc["seats"],
            doc["term"]["months"],
            doc["term"]["prepaid"],
            None,
        )
        account = quote(os.environ["DOCUSIGN_DEMO_ACCOUNT"], safe="")
        response = client.post(
            f"https://demo.docusign.net/restapi/v2.1/accounts/{account}/envelopes",
            headers={"Authorization": "Bearer " + os.environ["DOCUSIGN_DEMO_TOKEN"]},
            json={
                "transactionId": key,
                "status": "created",
                "emailSubject": "Review subscription proposal",
                "documents": [
                    {
                        "documentId": "1",
                        "name": "Subscription proposal",
                        "fileExtension": "pdf",
                        "documentBase64": base64.b64encode(pdf).decode(),
                    }
                ],
                "recipients": {
                    "signers": [{"recipientId": "1", "name": name, "email": email}]
                },
            },
        )
        response.raise_for_status()
        result = {
            "provider": "DocuSign demo",
            "id": response.json()["envelopeId"],
            "state": "draft",
        }
    else:
        raise ValueError("Unknown sandbox provider")
    room.vault.job("settlement:" + key, result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("call")
    p.add_argument("--seats", type=int, required=True)
    p.add_argument("--months", type=int, required=True)
    p.add_argument("--prepaid", action="store_true")
    p.add_argument("--stage", choices=["stripe", "docusign"])
    p.add_argument("--reviewer-email")
    p.add_argument("--reviewer-name")
    a = p.parse_args()
    room = open_room()
    doc = plan(room, a.call, a.seats, a.months, a.prepaid)
    if a.stage:
        if not a.reviewer_email or not a.reviewer_name:
            p.error("Set the internal reviewer's email and name for sandbox staging")
        with httpx.Client(timeout=25) as client:
            doc = stage(room, doc, a.reviewer_email, a.reviewer_name, a.stage, client)
    print(json.dumps(doc, indent=2))
