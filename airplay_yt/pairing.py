"""ctypes wrapper for UxPlay's pairing.c (+crypto.c +srp.c).

POST /pair-setup (32B req) -> our Ed25519 pubkey (32B).
POST /pair-verify data[0]==1 (4+32+32 req) -> X25519 pubkey + Ed25519 sig (96B).
POST /pair-verify data[0]==0 (4+64 req) -> 200 if client's sig verifies.
"""
import ctypes
import os

_lib = ctypes.CDLL(os.path.join(os.path.dirname(__file__), "..",
                                "libpairing.so"))
_lib.pairing_init_generate.restype = ctypes.c_void_p
_lib.pairing_init_generate.argtypes = [ctypes.c_char_p, ctypes.c_char_p,
                                       ctypes.POINTER(ctypes.c_int)]
_lib.pairing_get_public_key.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
_lib.pairing_session_init.restype = ctypes.c_void_p
_lib.pairing_session_init.argtypes = [ctypes.c_void_p]
_lib.pairing_session_set_setup_status.argtypes = [ctypes.c_void_p]
_lib.pairing_session_check_handshake_status.restype = ctypes.c_int
_lib.pairing_session_check_handshake_status.argtypes = [ctypes.c_void_p]
_lib.pairing_session_handshake.restype = ctypes.c_int
_lib.pairing_session_handshake.argtypes = [ctypes.c_void_p, ctypes.c_char_p,
                                           ctypes.c_char_p]
_lib.pairing_session_get_public_key.restype = ctypes.c_int
_lib.pairing_session_get_public_key.argtypes = [ctypes.c_void_p,
                                                ctypes.c_char_p]
_lib.pairing_session_get_signature.restype = ctypes.c_int
_lib.pairing_session_get_signature.argtypes = [ctypes.c_void_p,
                                               ctypes.c_char_p]
_lib.pairing_session_finish.restype = ctypes.c_int
_lib.pairing_session_finish.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
_lib.pairing_session_destroy.argtypes = [ctypes.c_void_p]
_lib.pairing_destroy.argtypes = [ctypes.c_void_p]

ED25519_KEY_SIZE = 32
X25519_KEY_SIZE = 32
SIG_SIZE = 64


class Pairing:
    """Device identity (Ed25519 keypair) — one per server."""

    def __init__(self, device_id="airplay-yt",
                 keyfile="/tmp/airplay-yt-pairing-key.pem"):
        # keyfile "" would segfault strlen(); a real path persists our Ed25519
        # identity so the advertised pk stays stable across restarts.
        result = ctypes.c_int(0)
        self._p = _lib.pairing_init_generate(
            device_id.encode(), keyfile.encode(), ctypes.byref(result))
        if not self._p or result.value < 0:
            # result==1 just means "fresh key written to keyfile"
            raise RuntimeError(f"pairing_init_generate: {result.value}")

    def public_key(self):
        out = ctypes.create_string_buffer(ED25519_KEY_SIZE)
        _lib.pairing_get_public_key(self._p, out)
        return out.raw

    def session(self):
        return PairingSession(self._p)

    def __del__(self):
        if getattr(self, "_p", None):
            _lib.pairing_destroy(self._p)


class PairingSession:
    """Per-connection pair-verify state."""

    def __init__(self, pairing_ptr):
        self._s = _lib.pairing_session_init(pairing_ptr)

    def mark_setup(self):
        _lib.pairing_session_set_setup_status(self._s)

    def handshake_done(self):
        return bool(_lib.pairing_session_check_handshake_status(self._s))

    def handshake(self, ecdh_theirs, ed_theirs):
        """Step 1: ingest client's X25519 + Ed25519 pubkeys."""
        if _lib.pairing_session_handshake(self._s, ecdh_theirs, ed_theirs):
            raise ValueError("pair-verify handshake failed")

    def response(self):
        """Our X25519 pubkey (32) + Ed25519 signature (64)."""
        ecdh = ctypes.create_string_buffer(X25519_KEY_SIZE)
        sig = ctypes.create_string_buffer(SIG_SIZE)
        if _lib.pairing_session_get_public_key(self._s, ecdh):
            raise ValueError("get_public_key failed")
        if _lib.pairing_session_get_signature(self._s, sig):
            raise ValueError("get_signature failed")
        return ecdh.raw + sig.raw

    def finish(self, signature):
        """Step 0: verify client's signature; True if valid."""
        return _lib.pairing_session_finish(self._s, signature) == 0

    def __del__(self):
        if getattr(self, "_s", None):
            _lib.pairing_session_destroy(self._s)
