"""Application wide constants.

Values that are policy rather than configuration live here so that they are
discoverable in one place and cannot drift between modules.
"""

from __future__ import annotations

from typing import Final

# --- Identity ---------------------------------------------------------------
APP_ID: Final = "shifa-clinic-suite"
APP_DISPLAY_NAME: Final = "Shifa Clinic Suite"
ORG_NAME: Final = "Shifa Clinic"
#: Owning practice.
CLINIC_NAME: Final = "Shifa Clinic"
#: Clinic owner, seeded as the initial administrator.
CLINIC_OWNER: Final = "Dr. Noor Faraz Afridi"
ORG_DOMAIN: Final = "shifaclinic.local"

# --- Networking -------------------------------------------------------------
#: Default TCP port for the encrypted LAN API (server mode).
DEFAULT_NET_PORT: Final = 8770
#: Default UDP port for multicast discovery beacons.
DEFAULT_DISCOVERY_PORT: Final = 8771
#: Multicast group used for discovery (administratively scoped range).
DISCOVERY_MULTICAST_GROUP: Final = "239.255.77.88"
#: Magic prefix on every discovery datagram so foreign traffic is ignored.
DISCOVERY_MAGIC: Final = b"SHIFADSC1"
#: Seconds between discovery beacons while the server is running.
DISCOVERY_BEACON_INTERVAL_SEC: Final = 4.0

# --- Security ---------------------------------------------------------------
SCRYPT_N: Final = 2**14
SCRYPT_R: Final = 8
SCRYPT_P: Final = 1
SALT_BYTES: Final = 32
PASSWORD_MIN_LENGTH: Final = 8
AES_NONCE_BYTES: Final = 12
KDF_ITERATIONS: Final = 390_000

# --- Pakistan specifics -----------------------------------------------------
CURRENCY_CODE: Final = "PKR"
CURRENCY_SYMBOL: Final = "\u20a8"          # ₨
CURRENCY_SYMBOL_WORD: Final = "Rs"
DEFAULT_TIMEZONE: Final = "Asia/Karachi"
UTC_OFFSET_HOURS: Final = 5
#: CNIC = 13 digits, optionally written 12345-1234567-1
CNIC_REGEX: Final = r"^\d{5}-?\d{7}-?\d$"
#: NTN = 7 digits + 1 check digit
NTN_REGEX: Final = r"^\d{7}-?\d$"
#: Pakistani mobile numbers: +92 3xx xxxxxxx or 03xx xxxxxxx
PHONE_REGEX: Final = r"^(?:\+92|0)?3\d{2}[\s-]?\d{7}$"
LANDLINE_REGEX: Final = r"^(?:\+92|0)?\d{2,5}[\s-]?\d{6,8}$"

# --- Money ------------------------------------------------------------------
#: All monetary values are stored as INTEGER paisa (1 PKR = 100 paisa).
#: Floating point is never used for money anywhere in the system.
PAISA_PER_UNIT: Final = 100

# --- Autosave ---------------------------------------------------------------
DEFAULT_AUTOSAVE_INTERVAL_SEC: Final = 5
DEFAULT_AUTOSAVE_KEEP: Final = 20

# --- Logging ----------------------------------------------------------------
LOG_FORMAT: Final = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
LOG_DATE_FORMAT: Final = "%Y-%m-%d %H:%M:%S"

# --- Limits (defensive caps against runaway input) --------------------------
MAX_NAME_LEN: Final = 120
MAX_TEXT_LEN: Final = 4_000
MAX_NOTE_LEN: Final = 20_000
MAX_SEARCH_RESULTS: Final = 500
DEFAULT_PAGE_SIZE: Final = 50

# --- UI ---------------------------------------------------------------------
SPLASH_MIN_VISIBLE_MS: Final = 350
TARGET_COLD_START_MS: Final = 2_500
