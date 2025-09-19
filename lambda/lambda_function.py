import os, json, time, hmac, hashlib, base64, uuid, urllib.request
from decimal import Decimal
import boto3

dynamodb = boto3.resource("dynamodb").Table(os.environ["DDB_TABLE"])
secrets = boto3.client("secretsmanager")
sns = boto3.client("sns")

API_BASE = os.environ.get("API_BASE", "https://api.coinbase.com")
SECRET_NAME = os.environ["SECRET_NAME"]
SNS_TOPIC_ARN = os.environ["SNS_TOPIC_ARN"]

# -------- Helpers --------
def http_get(path, headers=None):
    req = urllib.request.Request(API_BASE + path, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())

def http_post(path, body, headers=None):
    data = json.dumps(body).encode()
    req = urllib.request.Request(API_BASE + path, data=data, headers=headers or {}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())

def load_keys():
    sec = secrets.get_secret_value(SecretId=SECRET_NAME)
    obj = json.loads(sec["SecretString"])
    return obj["COINBASE_API_KEY"], obj["COINBASE_API_SECRET"]

def sign_request(secret_b64, timestamp, method, request_path, body=""):
    key = base64.b64decode(secret_b64)
    prehash = f"{timestamp}{method}{request_path}{body}".encode()
    sig = hmac.new(key, prehash, hashlib.sha256).digest()
    return base64.b64encode(sig).decode()

def cb_headers(api_key, signature, timestamp):
    return {
        "Content-Type": "application/json",
        "CB-ACCESS-KEY": api_key,
        "CB-ACCESS-SIGN": signature,
        "CB-ACCESS-TIMESTAMP": timestamp,
    }

def get_ticker_price(product_id):
    path = f"/api/v3/brokerage/products/{product_id}/ticker"
    data = http_get(path)
    return Decimal(data.get("price") or data.get("best_ask") or data.get("best_bid"))

def place_market_order(product_id, side, base_size):
    body = {
        "client_order_id": str(uuid.uuid4()),
        "product_id": product_id,
        "side": side,
        "order_configuration": {
            "market_market_ioc": {
                "base_size": str(base_size)
            }
        }
    }
    body_json = json.dumps(body, separators=(",", ":"))
    api_key, api_secret = load_keys()
    ts = str(int(time.time()))
    path = "/api/v3/brokerage/orders"
    sig = sign_request(api_secret, ts, "POST", path, body_json)
    headers = cb_headers(api_key, sig, ts)
    return http_post(path, body, headers=headers)

def notify_email(subject, message):
    sns.publish(
        TopicArn=SNS_TOPIC_ARN,
        Subject=subject[:100],
        Message=message
    )

# -------- Lambda Handler --------
def handler(event, context):
    rules = dynamodb.scan()["Items"]
    results = []

    for rule in rules:
        if rule.get("status") != "active":
            continue

        rid = rule["rule_id"]
        product = rule["product_id"]
        trigger_type = rule["trigger_type"]
        trigger_price = Decimal(str(rule["trigger_price"]))
        side = rule["side"].upper()
        size = rule["size"]

        price = get_ticker_price(product)
        cond = (price >= trigger_price) if trigger_type == "gte" else (price <= trigger_price)

        if cond:
            result = place_market_order(product, side, size)
            order_id = result.get("order_id", "unknown")

            dynamodb.update_item(
                Key={"rule_id": rid},
                UpdateExpression="SET #s = :fired, fired_at = :ts, fired_price = :p, order_id = :o",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":fired": "fired",
                    ":ts": int(time.time()),
                    ":p": str(price),
                    ":o": order_id,
                }
            )

            msg = (
                f"Trade Executed!\n\n"
                f"Rule: {rid}\n"
                f"Side: {side}\n"
                f"Product: {product}\n"
                f"Executed Price: {price}\n"
                f"Size: {size}\n"
                f"Order ID: {order_id}\n"
                f"Timestamp: {int(time.time())}"
            )
            notify_email(f"[TRADE] {side} {product} @ {price}", msg)
            results.append({"rule_id": rid, "executed": True, "price": str(price)})
        else:
            results.append({"rule_id": rid, "executed": False, "price": str(price)})

    return {"results": results}

