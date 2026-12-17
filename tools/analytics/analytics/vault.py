"""Explicit randomized CSFLE. Never recreate a missing key on an ordinary read."""
import os
from pathlib import Path

from bson.binary import Binary
from pymongo.encryption import Algorithm, ClientEncryption


def keygen(path):
    with open(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as output:
        output.write(os.urandom(96))


def read_key(path):
    key = Path(path).read_bytes()
    if len(key) != 96:
        raise ValueError("Expected exactly 96 bytes in the master key file")
    return key


class Vault:
    labels = ("financial-api", "payer-contacts")
    namespace = "sensitive.__keyVault"

    def __init__(self, client, path):
        self.client = client
        self.keys = client.sensitive["__keyVault"]
        self.master = read_key(path)
        self.encryption = ClientEncryption(
            {alias: {"key": self.master} for alias in ("local", "local:next")},
            self.namespace, client, self.keys.codec_options
        )

    def initialize(self):
        self.keys.create_index("keyAltNames", unique=True,
                               partialFilterExpression={"keyAltNames": {"$exists": True}})
        for label in self.labels:
            if self.encryption.get_key_by_alt_name(label) is None:
                self.encryption.create_data_key("local", key_alt_names=[label])
        self.verify()

    def seal(self, document, *, payer=False):
        return self.encryption.encrypt(document, Algorithm.AEAD_AES_256_CBC_HMAC_SHA_512_Random,
                                       key_alt_name=self.labels[int(payer)])

    def open(self, encrypted):
        if not isinstance(encrypted, Binary) or encrypted.subtype != 6:
            raise ValueError("Refusing plaintext credential or payer document")
        return self.encryption.decrypt(encrypted)

    def verify(self):
        for payer in (False, True):
            if self.open(self.seal({"probe": True}, payer=payer)) != {"probe": True}:
                raise ValueError("Encryption verification failed")

    def rotate(self, new_path):
        # Run offline. Rewrap only these two DEKs and preserve the data ciphertext.
        self.verify()
        keys = [self.encryption.get_key_by_alt_name(label) for label in self.labels]
        source, = {key["masterKey"]["provider"] for key in keys}
        target = "local:next" if source == "local" else "local"
        providers = {source: {"key": self.master}, target: {"key": read_key(new_path)}}
        with ClientEncryption(providers, self.namespace, self.client, self.keys.codec_options) as enc:
            enc.rewrap_many_data_key({"_id": {"$in": [k["_id"] for k in keys]}}, provider=target)
        Vault(self.client, new_path).verify()
