import os
import json
import time
import uuid

import sentry_sdk
from fastapi import FastAPI, Depends, HTTPException, Request, Header
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.orm import Session

# Importing database also loads the .env file.
from database import engine, redis_client, Base, get_db
from models import Listing, Order, Payment
from logging_setup import log_info, log_warning, log_error
from break_switches import SWITCHES, is_on, set_switch
import payment_provider

# ---------- Sentry ----------
# Start Sentry before creating the app, so it can catch everything.
# This is written for sentry-sdk 3.x.
sentry_sdk.init(
    dsn=os.getenv("SENTRY_DSN"),
    environment="local",                       # later: "production"
    release=os.getenv("APP_VERSION", "dev"),   # later: the git commit of each deploy
    traces_sample_rate=1.0,                    # record timing for every request
)

# Create any tables that don't exist yet.
Base.metadata.create_all(engine)

app = FastAPI(title="Shopfront API")


# ---------- Log every request ----------

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Runs around every request: gives it an ID, times it, and logs the result."""
    request_id = uuid.uuid4().hex[:8]
    request.state.request_id = request_id

    # Put the request ID on everything Sentry records for this request:
    # set_tag puts it on error events, set_attribute puts it on traces (SDK 3.x).
    sentry_sdk.set_tag("request_id", request_id)
    sentry_sdk.set_attribute("request_id", request_id)

    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = round((time.perf_counter() - start) * 1000)
        log_error(
            "request_failed",
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            status=500,
            duration_ms=duration_ms,
        )
        raise   # let FastAPI and Sentry handle the crash as normal

    duration_ms = round((time.perf_counter() - start) * 1000)
    log_info(
        "request_finished",
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status=response.status_code,
        duration_ms=duration_ms,
    )
    response.headers["X-Request-ID"] = request_id
    return response


# ---------- Request bodies (what the client sends us) ----------

class OrderRequest(BaseModel):
    listing_id: int
    quantity: int


class PaymentRequest(BaseModel):
    order_id: int


class SwitchRequest(BaseModel):
    on: bool


# ---------- Helpers ----------

def listing_to_dict(listing):
    return {
        "id": listing.id,
        "title": listing.title,
        "price_cents": listing.price_cents,
        "stock": listing.stock,
    }


def order_to_dict(order):
    return {
        "id": order.id,
        "listing_id": order.listing_id,
        "quantity": order.quantity,
        "total_cents": order.total_cents,
        "status": order.status,
    }


def charge_card(amount_cents):
    """Charge the customer's card through our external payment provider."""
    return payment_provider.charge(amount_cents)


def check_admin_token(x_admin_token: str = Header(default="")):
    """Only allow the request if the X-Admin-Token header matches ADMIN_TOKEN in .env."""
    if x_admin_token != os.getenv("ADMIN_TOKEN"):
        raise HTTPException(status_code=403, detail="Wrong admin token")


# Sales tax by product type, in percent.
TAX_RATES = {
    "chair": 10,
    "table": 10,
    "desk": 10,
    "lamp": 10,
}


def tax_rate_for(title):
    """Find the tax rate for a product from the words in its title."""
    for word, rate in TAX_RATES.items():
        if word in title.lower():
            return rate


# ---------- Endpoints ----------

@app.get("/health")
def health():
    database_ok = False
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database_ok = True
    except Exception as error:
        log_error("health_database_failed", error=str(error))

    redis_ok = False
    try:
        redis_client.ping()
        redis_ok = True
    except Exception as error:
        log_error("health_redis_failed", error=str(error))

    if database_ok and redis_ok:
        status = "ok"
    else:
        status = "degraded"

    return {"status": status, "database": database_ok, "redis": redis_ok}


@app.get("/listings")
def search_listings(request: Request, search: str = "", db: Session = Depends(get_db)):
    cache_key = f"listings:search:{search.lower()}"

    cached = redis_client.get(cache_key)
    if cached is not None:
        log_info("listings_cache_hit", request_id=request.state.request_id, search=search)
        return {"source": "cache", "listings": json.loads(cached)}

    log_info("listings_cache_miss", request_id=request.state.request_id, search=search)

    # Step 1: ask the database, and time it.
    query_start = time.perf_counter()
    query = select(Listing).where(Listing.title.ilike(f"%{search}%"))
    listings = db.scalars(query).all()
    db_query_ms = round((time.perf_counter() - query_start) * 1000)

    results = [listing_to_dict(listing) for listing in listings]

    # Step 2: save the result in the cache, and time it.
    cache_start = time.perf_counter()
    redis_client.set(cache_key, json.dumps(results), ex=60)
    cache_write_ms = round((time.perf_counter() - cache_start) * 1000)

    # One line that says how long each step took.
    log_info("listings_search_timing", request_id=request.state.request_id,
             path="/listings", search=search,
             db_query_ms=db_query_ms, cache_write_ms=cache_write_ms)

    return {"source": "database", "listings": results}


@app.get("/listings/{listing_id}")
def get_listing(listing_id: int, db: Session = Depends(get_db)):
    listing = db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="Listing not found")
    return listing_to_dict(listing)


@app.post("/orders")
def create_order(request: Request, body: OrderRequest, db: Session = Depends(get_db)):
    request_id = request.state.request_id

    listing = db.get(Listing, body.listing_id)
    if listing is None:
        log_warning("order_rejected", request_id=request_id, reason="listing_not_found",
                    listing_id=body.listing_id)
        raise HTTPException(status_code=404, detail="Listing not found")

    if body.quantity <= 0:
        log_warning("order_rejected", request_id=request_id, reason="bad_quantity",
                    quantity=body.quantity)
        raise HTTPException(status_code=400, detail="Quantity must be at least 1")

    if listing.stock < body.quantity:
        log_warning("order_rejected", request_id=request_id, reason="not_enough_stock",
                    listing_id=listing.id, stock=listing.stock, quantity=body.quantity)
        raise HTTPException(status_code=400, detail="Not enough stock")

    # Work out the total, with sales tax.
    subtotal_cents = listing.price_cents * body.quantity
    tax_percent = tax_rate_for(listing.title)
    total_cents = subtotal_cents + (subtotal_cents * tax_percent // 100)

    listing.stock = listing.stock - body.quantity
    order = Order(
        listing_id=listing.id,
        quantity=body.quantity,
        total_cents=total_cents,
        status="pending",
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    log_info("order_created", request_id=request_id, order_id=order.id,
             listing_id=listing.id, quantity=order.quantity, total_cents=order.total_cents)

    return order_to_dict(order)


@app.get("/orders/{order_id}")
def get_order(order_id: int, db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")
    return order_to_dict(order)


@app.post("/payments")
def pay_for_order(request: Request, body: PaymentRequest, db: Session = Depends(get_db)):
    request_id = request.state.request_id

    order = db.get(Order, body.order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.status != "pending":
        log_warning("payment_rejected", request_id=request_id, order_id=order.id,
                    reason=f"order_already_{order.status}")
        raise HTTPException(status_code=400, detail=f"Order is already {order.status}")

    succeeded = charge_card(order.total_cents)

    payment = Payment(
        order_id=order.id,
        amount_cents=order.total_cents,
        status="succeeded" if succeeded else "failed",
    )
    db.add(payment)

    if succeeded:
        order.status = "paid"

    db.commit()
    db.refresh(payment)

    if succeeded:
        log_info("payment_succeeded", request_id=request_id, order_id=order.id,
                 payment_id=payment.id, amount_cents=payment.amount_cents)
    else:
        log_error("payment_failed", request_id=request_id, order_id=order.id,
                  payment_id=payment.id, amount_cents=payment.amount_cents)

    return {"payment_id": payment.id, "status": payment.status, "order": order_to_dict(order)}


# ---------- Admin: break switches ----------

@app.get("/admin/switches", dependencies=[Depends(check_admin_token)])
def list_switches():
    """See which break switches are on."""
    return SWITCHES


@app.post("/admin/switches/{name}", dependencies=[Depends(check_admin_token)])
def change_switch(request: Request, name: str, body: SwitchRequest):
    """Turn one break switch on or off."""
    found = set_switch(name, body.on)
    if not found:
        raise HTTPException(status_code=404, detail=f"No switch called {name}")

    log_warning("break_switch_changed", request_id=request.state.request_id,
                switch=name, on=body.on)
    return SWITCHES


# ---------- Test endpoint ----------

@app.get("/debug/error")
def debug_error():
    """Crash on purpose, to check that Sentry receives errors."""
    result = 1 / 0
    return {"result": result}