"""★ 인앱결제 단위 테스트 — 가짜 영수증·가짜 스토어 서버·메모리 Mongo.

실행 (backend_9004 에서):
  IAP_SSM_DISABLED=1 python -m pytest tests/test_iap_star.py -q
필요: pytest pytest-asyncio mongomock-motor httpx pyjwt[crypto] cryptography fastapi (+ 앱 import 용 redis minio asyncpg sqlalchemy pydantic-settings)

애플: 시험용 루트·중간·leaf 인증서를 만들어 '애플처럼' 서명한 거래(JWS)를 만든다.
구글: 시험용 서비스 계정 키를 만들고, 토큰·구매 조회·소비·환불 목록 API 를 흉내 낸다.
"""

import asyncio
import base64
import json
import os
import time
from datetime import datetime, timedelta, timezone

os.environ["IAP_SSM_DISABLED"] = "1"

import httpx
import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID, ObjectIdentifier
from mongomock_motor import AsyncMongoMockClient

from app.routes import stars as routes
from app.services import iap_verify as iv
from app.services import star_wallet as sw
from app.services.star_wallet import StarError

pytestmark = pytest.mark.asyncio

BUNDLE = "com.maidol.app"


# ---------------------------------------------------------------------------
# 가짜 애플 인증서·서명
# ---------------------------------------------------------------------------

def _cert(subject_cn, key, issuer_cn, issuer_key, *, ca, oid=None):
    now = datetime.now(timezone.utc)
    b = (x509.CertificateBuilder()
         .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)]))
         .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn)]))
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if oid:
        b = b.add_extension(x509.UnrecognizedExtension(ObjectIdentifier(oid), b"\x05\x00"), critical=False)
    return b.sign(issuer_key, hashes.SHA256())


def make_apple_pki():
    root_k, int_k, leaf_k = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
    root = _cert("Fake Apple Root CA - G3", root_k, "Fake Apple Root CA - G3", root_k, ca=True)
    inter = _cert("Fake WWDR", int_k, "Fake Apple Root CA - G3", root_k, ca=True, oid=iv._APPLE_INTERMEDIATE_OID)
    leaf = _cert("Fake StoreKit", leaf_k, "Fake WWDR", int_k, ca=False, oid=iv._APPLE_LEAF_OID)
    return {"root": root, "inter": inter, "leaf": leaf, "leaf_key": leaf_k}


def apple_sign(pki, payload: dict) -> str:
    x5c = [base64.b64encode(c.public_bytes(serialization.Encoding.DER)).decode()
           for c in (pki["leaf"], pki["inter"], pki["root"])]
    return jwt.encode(payload, pki["leaf_key"], algorithm="ES256", headers={"x5c": x5c})


PKI = make_apple_pki()
OTHER_PKI = make_apple_pki()  # 가짜 루트(공격자)


def apple_tx(tid, product="star_3", *, user=None, env="Production", revoked=False, bundle=BUNDLE, qty=1):
    tx = {"transactionId": str(tid), "originalTransactionId": str(tid), "bundleId": bundle,
          "productId": product, "purchaseDate": int(time.time() * 1000), "quantity": qty,
          "type": "Consumable", "environment": env}
    if user:
        tx["appAccountToken"] = iv.account_token(user)
    if revoked:
        tx["revocationDate"] = int(time.time() * 1000)
        tx["revocationReason"] = 0
    return tx


class FakeStores:
    """애플·구글 서버 흉내. httpx.MockTransport 로 iap_verify 의 모든 호출을 받는다."""

    def __init__(self):
        self.apple_prod = {}     # tid -> tx dict
        self.apple_sandbox = {}
        self.apple_pki = PKI
        self.google = {}         # token -> purchase dict
        self.voided = []         # [{purchaseToken, orderId}]
        self.consumed = []
        self.calls = []

    def handler(self, req: httpx.Request):
        url = str(req.url)
        self.calls.append(url)
        if "storekit" in url:
            assert req.headers["authorization"].startswith("Bearer ")
            tid = url.rsplit("/", 1)[-1]
            store = self.apple_sandbox if "sandbox" in url else self.apple_prod
            if tid not in store:
                return httpx.Response(404, json={"errorCode": 4040010})
            return httpx.Response(200, json={"signedTransactionInfo": apple_sign(self.apple_pki, store[tid])})
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(200, json={"access_token": "g-at", "expires_in": 3600})
        if "voidedpurchases" in url:
            return httpx.Response(200, json={"voidedPurchases": self.voided})
        if url.endswith(":consume"):
            self.consumed.append(url)
            return httpx.Response(204)
        if "/purchases/products/" in url:
            token = url.rsplit("/", 1)[-1]
            if token not in self.google:
                return httpx.Response(404)
            return httpx.Response(200, json=self.google[token])
        return httpx.Response(500)


@pytest.fixture
def stores(monkeypatch):
    fs = FakeStores()
    real = httpx.AsyncClient
    monkeypatch.setattr(iv.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(fs.handler)))
    apple_key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    g_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    env = {
        "APPLE_IAP_ISSUER_ID": "issuer-test", "APPLE_IAP_KEY_ID": "KEYTEST", "APPLE_IAP_PRIVATE_KEY": apple_key,
        "APPLE_ROOT_CA_G3_PEM": PKI["root"].public_bytes(serialization.Encoding.PEM).decode(),
        "GOOGLE_PLAY_SA_JSON": json.dumps({"client_email": "sa@test.iam.gserviceaccount.com",
                                           "private_key": g_key, "private_key_id": "k1",
                                           "token_uri": "https://oauth2.googleapis.com/token"}),
        "GOOGLE_RTDN_PUSH_TOKEN": "push-secret",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    iv._g_token.update({"value": None, "exp": 0})
    return fs


@pytest.fixture
def db(monkeypatch):
    d = AsyncMongoMockClient()["maidol_test"]
    monkeypatch.setattr(sw, "get_mongo", lambda: d)
    monkeypatch.setattr(routes, "get_mongo", lambda: d)
    sw._indexes_ready = False
    return d


def gp(token, product="star_1", *, user=None, state=0, test=False, consumed=0):
    p = {"purchaseState": state, "consumptionState": consumed, "orderId": "GPA." + token[-6:],
         "purchaseTimeMillis": str(int(time.time() * 1000)), "quantity": 1}
    if user:
        p["obfuscatedExternalAccountId"] = iv.account_token(user)
    if test:
        p["purchaseType"] = 0
    return p


# ---------------------------------------------------------------------------
# 애플 충전
# ---------------------------------------------------------------------------

async def test_apple_grant_star3_with_coupon(stores, db):
    stores.apple_prod["1001"] = apple_tx(1001, "star_3", user="u1")
    r = await routes.process_apple("u1", "1001")
    assert r["granted"] is True
    assert r["balance"]["stars"] == 3 and r["balance"]["coupons"] == 1 and r["balance"]["total"] == 4


async def test_all_products_amounts(stores, db):
    want = {"star_1": (1, 0), "star_3": (3, 1), "star_5": (5, 2), "star_10": (10, 3)}
    for i, (pid, (s, c)) in enumerate(want.items()):
        stores.apple_prod[str(2000 + i)] = apple_tx(2000 + i, pid, user="u_" + pid)
        r = await routes.process_apple("u_" + pid, str(2000 + i))
        assert (r["balance"]["stars"], r["balance"]["coupons"]) == (s, c)
    assert sw.PRODUCTS["star_10"]["price_krw"] == 49000 and sw.PRODUCTS["star_3"]["price_krw"] == 14700


async def test_apple_same_receipt_twice_grants_once(stores, db):
    stores.apple_prod["1002"] = apple_tx(1002, "star_5", user="u1")
    a = await routes.process_apple("u1", "1002")
    b = await routes.process_apple("u1", "1002")
    assert a["granted"] and not b["granted"]
    assert b["balance"]["stars"] == 5 and b["balance"]["coupons"] == 2
    assert routes._ok(b)["already"] is True and routes._ok(b)["finish"] is True


@pytest.fixture
def racy(monkeypatch):
    """잔액을 읽은 직후 다른 요청에 차례를 넘겨, 동시 요청이 정말 같은 잔액을 읽게 만든다."""
    real = sw._last
    reads = {"n": 0}

    async def slow_last(d, user_id):
        r = await real(d, user_id)
        reads["n"] += 1
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return r
    monkeypatch.setattr(sw, "_last", slow_last)
    return reads


async def test_apple_concurrent_same_receipt(stores, db, racy):
    stores.apple_prod["1003"] = apple_tx(1003, "star_1", user="u1")
    rs = await asyncio.gather(*[routes.process_apple("u1", "1003") for _ in range(6)], return_exceptions=True)
    assert sum(1 for r in rs if isinstance(r, dict) and r["granted"]) == 1
    assert (await sw.get_balance("u1", db))["stars"] == 1
    assert await db[sw.LEDGER].count_documents({"user_id": "u1"}) == 1


async def test_apple_receipt_reuse_by_other_account(stores, db):
    stores.apple_prod["1004"] = apple_tx(1004, "star_1")  # 계정 표시 없는 거래
    await routes.process_apple("u1", "1004")
    with pytest.raises(StarError) as e:
        await routes.process_apple("u2", "1004")
    assert e.value.code == "owned_by_other"
    assert (await sw.get_balance("u2", db))["total"] == 0


async def test_apple_account_token_mismatch(stores, db):
    stores.apple_prod["1005"] = apple_tx(1005, "star_1", user="someone_else")
    with pytest.raises(StarError) as e:
        await routes.process_apple("u1", "1005")
    assert e.value.code == "account_mismatch"


@pytest.mark.parametrize("kw,code", [
    ({"revoked": True}, "revoked"),
    ({"bundle": "com.other.app"}, "bundle_mismatch"),
    ({"product": "box_1"}, "unknown_product"),
    ({"qty": 2}, "bad_quantity"),
])
async def test_apple_bad_transactions(stores, db, kw, code):
    stores.apple_prod["1006"] = apple_tx(1006, **kw)
    with pytest.raises(StarError) as e:
        await routes.process_apple("u1", "1006")
    assert e.value.code == code
    assert routes._err(e.value).body and json.loads(routes._err(e.value).body)["finish"] is True


async def test_apple_sandbox_fallback_marked_test(stores, db):
    stores.apple_sandbox["1007"] = apple_tx(1007, "star_1", env="Sandbox")
    r = await routes.process_apple("u1", "1007")
    assert r["granted"] and r["purchase"]["test"] is True and r["purchase"]["environment"] == "Sandbox"


async def test_apple_not_found(stores, db):
    with pytest.raises(StarError) as e:
        await routes.process_apple("u1", "9999")
    assert e.value.code == "apple_not_found"


async def test_apple_forged_chain_rejected(stores, db):
    stores.apple_pki = OTHER_PKI  # 다른 루트로 서명한 가짜 응답
    stores.apple_prod["1008"] = apple_tx(1008, "star_10")
    with pytest.raises(StarError) as e:
        await routes.process_apple("u1", "1008")
    assert e.value.code == "bad_chain"


async def test_apple_tampered_signature_rejected(stores, db):
    good = apple_sign(PKI, apple_tx(1, "star_1"))
    h, p, s = good.split(".")
    fake_p = base64.urlsafe_b64encode(json.dumps(apple_tx(1, "star_10")).encode()).decode().rstrip("=")
    with pytest.raises(StarError) as e:
        iv.decode_apple_jws(".".join([h, fake_p, s]))
    assert e.value.code == "bad_signature"


async def test_not_configured_is_retryable(stores, db, monkeypatch):
    monkeypatch.delenv("APPLE_IAP_PRIVATE_KEY")
    with pytest.raises(StarError) as e:
        await routes.process_apple("u1", "1001")
    assert e.value.status == 503
    assert json.loads(routes._err(e.value).body)["finish"] is False


# ---------------------------------------------------------------------------
# 애플 환불 알림
# ---------------------------------------------------------------------------

def apple_notice(tid, ntype="REFUND", uuid_="n-1"):
    inner = apple_sign(PKI, apple_tx(tid, "star_3"))
    return apple_sign(PKI, {"notificationType": ntype, "notificationUUID": uuid_,
                            "data": {"bundleId": BUNDLE, "environment": "Production",
                                     "signedTransactionInfo": inner}})


async def test_apple_refund_revokes_once_and_debt_blocks_spend(stores, db):
    stores.apple_prod["3001"] = apple_tx(3001, "star_3", user="u1")
    await routes.process_apple("u1", "3001")
    for i in range(4):  # 쿠폰 1 + ★3 중 4개 다 씀
        await sw.spend("u1", "job%d" % i, db=db)
    stores.apple_prod["3001"] = apple_tx(3001, "star_3", user="u1", revoked=True)
    r1 = await routes.handle_apple_notification(apple_notice(3001, uuid_="n-a"))
    r2 = await routes.handle_apple_notification(apple_notice(3001, uuid_="n-b"))
    assert r1["handled"] and r1["revoked"] is True and r2["revoked"] is False
    bal = await sw.get_balance("u1", db)
    assert bal["stars"] == -3 and bal["coupons"] == -1 and bal["in_debt"]
    assert bal["display_stars"] == 0
    # 빚이 있으면 새로 충전해도 빚만큼은 못 씀
    stores.apple_prod["3002"] = apple_tx(3002, "star_1", user="u1")
    await routes.process_apple("u1", "3002")
    with pytest.raises(StarError) as e:
        await sw.spend("u1", "job_x", db=db)
    assert e.value.code == "insufficient"
    # 환불된 영수증을 다시 보내도 다시 주지 않음
    stores.apple_prod["3001"] = apple_tx(3001, "star_3", user="u1")  # (가정) 조회가 정상으로 보여도
    again = await routes.process_apple("u1", "3001")
    assert again["granted"] is False and again["refunded"] is True


async def test_apple_fake_refund_notice_ignored(stores, db):
    stores.apple_prod["3003"] = apple_tx(3003, "star_1", user="u1")
    await routes.process_apple("u1", "3003")
    r = await routes.handle_apple_notification(apple_notice(3003))  # 애플 조회로는 환불 아님
    assert r["handled"] is False
    assert (await sw.get_balance("u1", db))["stars"] == 1


async def test_apple_other_notice_types_recorded_only(stores, db):
    r = await routes.handle_apple_notification(apple_notice(3004, ntype="CONSUMPTION_REQUEST", uuid_="n-c"))
    assert r["handled"] is False
    assert await db[routes.NOTIFICATIONS].count_documents({"type": "CONSUMPTION_REQUEST"}) == 1


async def test_refund_before_grant_then_receipt_rejected(stores, db):
    stores.apple_prod["3005"] = apple_tx(3005, "star_1", user="u1", revoked=True)
    r = await routes.handle_apple_notification(apple_notice(3005, uuid_="n-d"))
    assert r["revoked"] is False
    with pytest.raises(StarError) as e:
        await routes.process_apple("u1", "3005")
    assert e.value.code == "revoked"


# ---------------------------------------------------------------------------
# 구글
# ---------------------------------------------------------------------------

async def test_google_grant_and_consume(stores, db):
    stores.google["tok-1"] = gp("tok-1", "star_10", user="u1")
    r = await routes.process_google("u1", "star_10", "tok-1")
    assert r["granted"] and r["balance"]["stars"] == 10 and r["balance"]["coupons"] == 3
    assert len(stores.consumed) == 1
    r2 = await routes.process_google("u1", "star_10", "tok-1")
    assert not r2["granted"] and r2["balance"]["stars"] == 10


async def test_google_pending_and_cancelled(stores, db):
    stores.google["tok-p"] = gp("tok-p", user="u1", state=2)
    stores.google["tok-c"] = gp("tok-c", user="u1", state=1)
    with pytest.raises(StarError) as e:
        await routes.process_google("u1", "star_1", "tok-p")
    assert e.value.code == "pending" and json.loads(routes._err(e.value).body)["finish"] is False
    with pytest.raises(StarError) as e:
        await routes.process_google("u1", "star_1", "tok-c")
    assert e.value.code == "revoked"


async def test_google_license_test_purchase_marked(stores, db):
    stores.google["tok-t"] = gp("tok-t", user="u1", test=True)
    r = await routes.process_google("u1", "star_1", "tok-t")
    assert r["purchase"]["test"] is True


async def test_google_voided_rtdn(stores, db):
    stores.google["tok-v"] = gp("tok-v", "star_5", user="u1")
    await routes.process_google("u1", "star_5", "tok-v")
    msg = {"packageName": BUNDLE, "eventTimeMillis": str(int(time.time() * 1000)),
           "voidedPurchaseNotification": {"purchaseToken": "tok-v", "orderId": "GPA.x", "productType": 2}}
    fake = await routes.handle_google_notification(msg)  # 아직 구글 환불 목록에 없음 → 무시
    assert fake["handled"] is False and (await sw.get_balance("u1", db))["stars"] == 5
    stores.voided.append({"purchaseToken": "tok-v", "orderId": "GPA.x"})
    r = await routes.handle_google_notification(msg)
    assert r["handled"] and r["revoked"]
    assert (await sw.get_balance("u1", db))["total"] == 0


async def test_google_rtdn_purchase_grants_without_app(stores, db):
    await routes._remember_account("u9", db=db)
    stores.google["tok-r"] = gp("tok-r", "star_3", user="u9")
    msg = {"packageName": BUNDLE, "oneTimeProductNotification":
           {"notificationType": 1, "purchaseToken": "tok-r", "sku": "star_3"}}
    r = await routes.handle_google_notification(msg)
    assert r["handled"] and r["granted"]
    # 그 뒤 앱이 같은 구매를 보내도 한 번만
    r2 = await routes.process_google("u9", "star_3", "tok-r")
    assert not r2["granted"] and r2["balance"]["stars"] == 3


async def test_google_sync_voided(stores, db):
    for t in ("s1", "s2"):
        stores.google[t] = gp(t, "star_1", user="u1")
        await routes.process_google("u1", "star_1", t)
    stores.voided = [{"purchaseToken": "s1"}, {"purchaseToken": "unknown"}]
    r = await routes.sync_google_voided(30, db=db)
    assert r == {"seen": 2, "revoked": 1}
    r = await routes.sync_google_voided(30, db=db)
    assert r["revoked"] == 0
    assert (await sw.get_balance("u1", db))["stars"] == 1


async def test_google_rtdn_route_token_check(stores, db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(routes.router)
    c = TestClient(app)
    data = base64.b64encode(json.dumps({"packageName": BUNDLE, "testNotification": {}}).encode()).decode()
    assert c.post("/api/stars/notify/google?token=wrong", json={"message": {"data": data}}).status_code == 403
    assert c.post("/api/stars/notify/google?token=push-secret", json={"message": {"data": data}}).status_code == 200


# ---------------------------------------------------------------------------
# 차감 틀
# ---------------------------------------------------------------------------

async def _give(db, user, pid, tid):
    return await sw.grant_purchase(user_id=user, platform="apple", purchase_id="apple:" + tid,
                                   product_id=pid, verified={}, db=db)


async def test_spend_coupon_first_idempotent_and_cancel(db):
    await _give(db, "u1", "star_3", "t1")  # ★3 + 쿠폰1
    r = await sw.spend("u1", "video:A", db=db)
    assert r["spent"] and r["balance"]["coupons"] == 0 and r["balance"]["stars"] == 3
    r = await sw.spend("u1", "video:A", db=db)  # 같은 작업 두 번 → 한 번만
    assert not r["spent"] and r["balance"]["total"] == 3
    await sw.spend("u1", "video:B", db=db)
    c = await sw.cancel_spend("u1", "video:A", db=db)
    assert c["cancelled"] and c["balance"]["coupons"] == 1 and c["balance"]["stars"] == 2
    c = await sw.cancel_spend("u1", "video:A", db=db)
    assert not c["cancelled"]


async def test_spend_insufficient(db):
    with pytest.raises(StarError) as e:
        await sw.spend("nobody", "video:Z", db=db)
    assert e.value.code == "insufficient" and e.value.status == 402


async def test_concurrent_spend_last_star(db, racy):
    await _give(db, "u1", "star_1", "t2")
    rs = await asyncio.gather(*[sw.spend("u1", "video:%d" % i, db=db) for i in range(5)], return_exceptions=True)
    ok = [r for r in rs if isinstance(r, dict) and r["spent"]]
    assert len(ok) == 1
    assert (await sw.get_balance("u1", db))["total"] == 0
    assert racy["n"] > 6  # 충돌 뒤 다시 읽은 흔적(재시도가 실제로 일어남)


async def test_history_and_separate_from_points(db):
    await _give(db, "u1", "star_5", "t3")
    await sw.spend("u1", "video:H", db=db)
    h = await sw.history("u1", db=db)
    assert [x["kind"] for x in h] == ["spend", "purchase"]
    assert h[1]["label"] == "충전" and h[1]["stars"] == 5 and h[1]["coupons"] == 2
    # 기존 ⭐ 포인트 컬렉션은 건드리지 않는다
    assert "point_balances" not in await db.list_collection_names()
    assert "point_events" not in await db.list_collection_names()


# --- 구매 자격: 본인확인(CI) 회원만 (대표 12-19) ---------------------------------
@pytest.mark.parametrize("row,allowed,reason", [
    ({"is_verified": True, "ci_hash": "h"}, True, None),
    ({"is_verified": False, "ci_hash": None}, False, "need_identity"),
    ({"is_verified": True, "ci_hash": None}, False, "need_identity"),
    (None, False, "need_identity"),
    ("boom", False, "check_failed"),
])
async def test_purchase_eligibility(monkeypatch, db, row, allowed, reason):
    from app.routes import stars as st

    async def fake(uid):
        if row == "boom":
            raise RuntimeError("pg down")
        return row
    monkeypatch.setattr(st, "_identity_row", fake)
    r = await st.purchase_eligibility("00000000-0000-0000-0000-000000000001")
    assert r == {"allowed": allowed, "reason": reason}


async def test_products_hides_account_token_when_not_verified(monkeypatch, db):
    from app.routes import stars as st

    async def unverified(uid):
        return {"is_verified": False, "ci_hash": None}
    monkeypatch.setattr(st, "_identity_row", unverified)
    r = await st.products(current_user={"id": "00000000-0000-0000-0000-000000000002"})
    assert r["account_token"] is None and r["purchase"]["reason"] == "need_identity"
    assert len(r["products"]) == 4

    async def verified(uid):
        return {"is_verified": True, "ci_hash": "h"}
    monkeypatch.setattr(st, "_identity_row", verified)
    r = await st.products(current_user={"id": "00000000-0000-0000-0000-000000000002"})
    assert r["account_token"] and r["purchase"]["allowed"] is True


# --- 어린이(만 13세 미만) 구매 불가 (대표 12-19) -----------------------------------
async def test_child_cannot_buy_even_if_verified(monkeypatch, db):
    from datetime import date
    from app.routes import stars as st

    today = date.today()
    child_birth = date(today.year - 10, 1, 1)
    adult_birth = date(today.year - 30, 1, 1)
    teen_birth = date(today.year - 16, 1, 1)
    for birth, expect in ((child_birth, "child"), (adult_birth, None), (teen_birth, None)):
        async def row(uid, b=birth):
            return {"is_verified": True, "ci_hash": "h", "birth_date": b}
        monkeypatch.setattr(st, "_identity_row", row)
        r = await st.purchase_eligibility("00000000-0000-0000-0000-000000000003")
        assert r["reason"] == expect and r["allowed"] is (expect is None)


# --- 차감 순서: 이벤트 ★ → 덤 쿠폰 → 산 ★ (대표 12-19) -------------------------------
async def test_spend_order_event_coupon_paid(db):
    await _give(db, "u9", "star_3", "t9")             # 산 ★3 + 쿠폰1
    await sw.grant_event("u9", "xmas:u9", amount=2, db=db)
    again = await sw.grant_event("u9", "xmas:u9", amount=2, db=db)
    assert not again["granted"]                        # 같은 이벤트는 한 번만
    b = await sw.get_balance("u9", db)
    assert (b["event"], b["coupons"], b["stars"], b["total"]) == (2, 1, 3, 6)

    steps = []
    for i in range(4):
        r = await sw.spend("u9", "v%d" % i, db=db)
        e = r["entry"]
        steps.append((e["event"], e["coupons"], e["stars"]))
    assert steps == [(-1, 0, 0), (-1, 0, 0), (0, -1, 0), (0, 0, -1)]

    r = await sw.spend("u9", "big", amount=2, db=db)   # 남은 산 ★2
    assert r["balance"]["total"] == 0
    c = await sw.cancel_spend("u9", "v0", db=db)       # 이벤트 ★로 쓴 건 이벤트 ★로 돌려받음
    assert c["balance"]["event"] == 1 and c["balance"]["stars"] == 0


async def test_spend_mixed_buckets_in_one_go(db):
    await _give(db, "u8", "star_5", "t8")              # 산 ★5 + 쿠폰2
    await sw.grant_event("u8", "e1", amount=1, db=db)
    r = await sw.spend("u8", "big", amount=5, db=db)
    e = r["entry"]
    assert (e["event"], e["coupons"], e["stars"]) == (-1, -2, -2)
    # 환불 회수는 산 ★·쿠폰만, 이벤트 ★은 건드리지 않는다
    await sw.revoke_purchase("apple:t8", db=db)
    b = await sw.get_balance("u8", db)
    assert b["event"] == 0 and b["stars"] == 3 - 5 and b["coupons"] == -2 and b["in_debt"]


# --- 환불 제한: 1년 안 "쓴 뒤 환불" 2번째부터 구매 제한 (대표 12-19) ------------------
@pytest.fixture
def people(monkeypatch):
    """회원 → (CI, 본인확인). 같은 CI 두 계정도 만들 수 있게."""
    table = {}

    async def row(uid):
        ci = table.get(uid)
        return {"is_verified": True, "ci_hash": ci, "birth_date": None} if ci else None

    async def ci_of(uid):
        return table.get(uid)
    monkeypatch.setattr(routes, "_identity_row", row)
    monkeypatch.setattr(routes, "_ci_of", ci_of)
    return table


async def _refund(db, tid):
    return await routes._revoke("apple:" + tid, reason="apple_refund", db=db)


async def test_unused_refund_not_counted(db, people):
    people["a1"] = "ciA"
    for i in range(3):                                     # 안 쓰고 환불(청약철회) 3번
        await _give(db, "a1", "star_3", "nu%d" % i)
        r = await _refund(db, "nu%d" % i)
        assert r["revoked"] and r["used_before_refund"] is False
    assert await routes.refund_strike_count("a1", "ciA", db=db) == 0
    assert (await routes.purchase_eligibility("a1", db=db))["allowed"] is True


async def test_second_used_refund_blocks_same_ci_and_admin_unblock(db, people):
    people["b1"] = "ciB"
    people["b2"] = "ciB"                                   # 같은 사람의 다른 계정
    await _give(db, "b1", "star_3", "u1")
    await sw.spend("b1", "v1", db=db)                      # 쓴 뒤
    r = await _refund(db, "u1")                            # 1번째 환불
    assert r["used_before_refund"] is True and r["balance"]["in_debt"]
    await _refund(db, "u1")                                # 같은 환불 알림 반복 → 한 번만 센다
    assert await routes.refund_strike_count("b1", "ciB", db=db) == 1
    assert (await routes.purchase_eligibility("b1", db=db))["allowed"] is True

    await _give(db, "b2", "star_1", "u2")
    await sw.spend("b2", "v2", db=db)
    await _refund(db, "u2")                                # 다른 계정, 같은 CI → 2번째
    for uid in ("b1", "b2"):
        assert (await routes.purchase_eligibility(uid, db=db)) == {"allowed": False, "reason": "refund_limit"}

    # 관리자 풀기 → 그 전 기록은 안 센다
    await db[routes.UNBLOCKS].insert_one({"_id": "ci:ciB", "at": datetime.now(timezone.utc)})
    assert (await routes.purchase_eligibility("b2", db=db))["allowed"] is True


async def test_old_strikes_outside_one_year_ignored(db, people):
    people["c1"] = "ciC"
    old = datetime.now(timezone.utc) - timedelta(days=400)
    await db[routes.STRIKES].insert_many([
        {"_id": "apple:o1", "key": "ci:ciC", "user_id": "c1", "at": old},
        {"_id": "apple:o2", "key": "ci:ciC", "user_id": "c1", "at": datetime.now(timezone.utc)},
    ])
    assert await routes.refund_strike_count("c1", "ciC", db=db) == 1
