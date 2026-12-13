"""The financial databases and the read-only membership source are independent."""
import os
import re
from uuid import UUID, uuid4

from pymongo import MongoClient, UpdateOne
from pymongo.errors import DuplicateKeyError

from . import search
from .config import environment, now, required
from .money import decode, encode
from .vault import Vault

TYPES = ("plaid", "paypal", "braintree", "eventbrite")
OPTIONAL_FIELDS = frozenset((
    "contact", "postedDate", "settledDate", "reference", "originalId", "fee", "net", "gross",
    "disbursementDate", "disbursementAmount", "disbursementCurrency", "fundsHeld",
))


def connect(name):
    return MongoClient(required(name), tz_aware=True, serverSelectionTimeoutMS=6000,
                       connectTimeoutMS=5000, socketTimeoutMS=30000, maxPoolSize=8,
                       appname="makerspace-analytics")


def directory():
    return connect("ANALYTICS_READONLY_URI").analytics.account_directory


class Store:
    @classmethod
    def configured(cls):
        client = connect("ANALYTICS_MONGODB_URI")
        source = connect("MEMBERSHIP_MONGODB_URI").get_default_database()
        return cls(client, source, Vault(client, os.environ["ANALYTICS_MASTER_KEY_FILE"]))

    def __init__(self, client, membership, vault):
        self.db = client.analytics
        self.transactions = client.transactions
        self.profiles = client.sensitive.credentials
        self.membership = membership
        self.vault = vault
        self.mode = environment()

    def initialize(self):
        # One environment per Atlas deployment. Never share provider accounts across modes.
        self.db.settings.update_one({"_id": "environment"}, {"$setOnInsert": {"mode": self.mode}}, upsert=True)
        self.check_mode()
        # If data already exists, missing keys require recovery, never replacement.
        if self.profiles.find_one({}, {"_id": 1}):
            self.vault.verify()
        else:
            self.vault.initialize()
        self.db.accounts.create_index("normalizedName", unique=True)
        self.db.accounts.create_index([("type", 1), ("providerAccountId", 1)], unique=True,
                                      partialFilterExpression={"providerAccountId": {"$type": "string"}})
        self.db.balance_snapshots.create_index([("accountId", 1), ("capturedAt", -1)])
        self.db.membership_snapshots.create_index("capturedAt")
        self.db.jobs.create_index("createdAt")
        if "account_directory" not in self.db.list_collection_names():
            self.db.create_collection("account_directory", viewOn="accounts",
                                      pipeline=[{"$project": {"name": 1, "type": 1, "status": 1}}])
        if "credentials" not in self.profiles.database.list_collection_names():
            self.profiles.database.create_collection("credentials", validator={"$jsonSchema": {
                "bsonType": "object", "required": ["ciphertext"],
                "properties": {"ciphertext": {"bsonType": "binData"}}}})

    def check_mode(self):
        if not self.db.settings.find_one({"_id": "environment", "mode": self.mode}):
            raise ValueError("Run init or select the correct environment")

    def authorized(self, team, user):
        if not user or not isinstance(user, str) or not team or team != os.getenv("SLACK_TEAM_ID"):
            return False
        links = list(self.membership.slack_users.find(
            {"slack_id": user, "invalidated_at": None}, {"member_id": 1}).limit(2))
        if len(links) != 1 or not links[0].get("member_id"):
            return False
        member = links[0]["member_id"]
        if self.membership.slack_users.count_documents(
                {"member_id": member, "invalidated_at": None}, limit=2) != 1:
            return False
        return self.membership.members.find_one({
            "_id": member, "merged_at": None, "role": {"$in": ["board_member", "admin"]},
            "status": {"$nin": ["revoked", "suspended"]}}, {"_id": 1}) is not None

    def add_account(self, kind, name, notes, actor):
        name = name.strip()
        if kind not in TYPES or not name or len(name) > 80 or len(notes) > 1500 or not name.isprintable():
            raise ValueError("Invalid account type, name or notes")
        uid = str(uuid4())
        doc = dict(_id=uid, name=name, normalizedName=name.casefold(), type=kind,
                   notes=notes.strip(), status="pending", environment=self.mode,
                   collection="acct_" + UUID(uid).hex, balances={}, createdAt=now(), createdBy=actor)
        try:
            self.db.accounts.insert_one(doc)
        except DuplicateKeyError:
            raise ValueError("Account name already exists") from None
        return uid

    def get(self, account_id):
        row = self.db.accounts.find_one({"_id": str(account_id), "environment": self.mode})
        if not row:
            raise ValueError("Unknown account")
        return decode(row)

    def accounts(self, include_pending=False):
        where = {"environment": self.mode}
        if not include_pending:
            where["status"] = "active"
        return [decode(row) for row in self.db.accounts.find(where).sort("name", 1)]

    def collection(self, account):
        return self.transactions["acct_" + UUID(account["_id"]).hex]

    def load_profile(self, profile, kind):
        doc = self.profiles.find_one({"_id": profile, "type": kind, "environment": self.mode})
        if not doc:
            raise ValueError("Unknown credential profile")
        return self.vault.open(doc["ciphertext"])

    def activate(self, account, profile, provider_id, credentials):
        if not re.fullmatch(r"[\w.-]{1,80}", profile) or not provider_id:
            raise ValueError("Invalid profile name or account selection")
        if account.get("providerAccountId", provider_id) != provider_id:
            raise ValueError("Cannot change the provider account behind imported history")
        coll = self.collection(account)
        coll.create_index([("activityDate", -1), ("_id", -1)])
        coll.create_index("amount")
        coll.create_index("providerId")
        if account["type"] == "braintree":
            coll.create_index("legacyId")
            coll.create_index("disbursementDate", sparse=True)
        coll.create_index("reconciliationId", sparse=True)
        self.profiles.update_one({"_id": profile, "type": account["type"], "environment": self.mode},
                                 {"$set": {"ciphertext": self.vault.seal(credentials), "updatedAt": now()}},
                                 upsert=True)
        self.db.accounts.update_one({"_id": account["_id"]}, {"$set": {
            "status": "active", "providerAccountId": provider_id, "credentialProfileId": profile}})

    def ingest(self, account, page):
        ops = []
        for original in page.transactions:
            row = dict(original)
            uid = row.pop("_id")
            contact = {key: row.pop(key) for key in ("payerName", "payerEmail", "subject", "memo", "invoiceId")
                       if key in row}
            if any(contact.values()):
                row["contact"] = self.vault.seal(contact, payer=True)
            row["removed"] = False
            update = {"$set": encode(row), "$setOnInsert": {"importedAt": now()}}
            update["$unset"] = {field: "" for field in OPTIONAL_FIELDS.difference(row)}
            if row["status"] not in ("posted", "settled"):
                update["$unset"]["runningBalance"] = ""
            ops.append(UpdateOne({"_id": uid}, update, upsert=True))
        for uid in page.removed:
            ops.append(UpdateOne({"_id": uid}, {"$set": {"removed": True}}))
        for i in range(0, len(ops), 100):
            self.collection(account).bulk_write(ops[i:i + 100])

    def rows(self, account, start, end):
        query = {"removed": {"$ne": True},
                 "activityDate": {"$gte": start.isoformat(), "$lte": end.isoformat()}}
        for row in self.collection(account).find(query, {"contact": 0}).batch_size(250):
            yield decode(row)

    def search(self, account_id, filters, cursor=None, *, cancelled=None):
        return search.page(self, self.get(account_id), filters, cursor, cancelled=cancelled)

    def export(self, account_id, filters, folder, *, actor="cli"):
        return search.export(self, self.get(account_id), filters, folder, actor=actor)
