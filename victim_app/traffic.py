import random
import time
import requests

import os
BASE_URL = os.getenv("SHOP_URL", "http://127.0.0.1:8000")   # local by default, cloud if SHOP_URL is set

SEARCH_WORDS = ["chair", "table", "lamp", "desk", "stool", "shelf", "bean", "bed"]


def do_search():
    """A customer searching for something."""
    word = random.choice(SEARCH_WORDS)
    return requests.get(f"{BASE_URL}/listings", params={"search": word}, timeout=15)


def do_order_and_pay():
    """A customer buying one item and paying for it."""
    listing_id = random.randint(1, 10)
    quantity = random.randint(1, 6)   # customers buy between 1 and 6 items
    order_response = requests.post(
        f"{BASE_URL}/orders",
        json={"listing_id": listing_id, "quantity": quantity},
        timeout=15,
    )
    # If the order failed (for example, out of stock), stop here.
    if order_response.status_code != 200:
        return order_response

    order_id = order_response.json()["id"]
    return requests.post(f"{BASE_URL}/payments", json={"order_id": order_id}, timeout=15)


print("Sending fake traffic. Press Ctrl+C to stop.")

while True:
    # 7 out of 10 customers just search, 3 out of 10 buy something.
    if random.random() < 0.7:
        action_name = "search"
        action = do_search
    else:
        action_name = "buy"
        action = do_order_and_pay

    start = time.perf_counter()
    try:
        response = action()
        result = response.status_code
    except requests.RequestException as error:
        result = f"failed ({type(error).__name__})"
    duration_ms = round((time.perf_counter() - start) * 1000)

    print(f"{action_name:<6} result={result}  took={duration_ms}ms")
    time.sleep(1)   # wait a second between customers