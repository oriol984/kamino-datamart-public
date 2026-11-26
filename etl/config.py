"""Configuració de l'ETL: què es descarrega i d'on.

Afegir una reserva nova només requereix afegir-la a RESERVES (RF6, RNF7).
"""
from datetime import datetime, timezone
from pathlib import Path

# --- Fonts ---
KAMINO_API = "https://api.kamino.finance"
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={serie}"

# Mercat principal de Kamino Lend (Main Market)
MARKET = "7u3HeHxYDLhnCoErrtycNokbQYbWGzLs6JSDqGAv5PfF"

# Conjunt de comparació (PAC2, apartat 4.5): símbol -> adreça de la reserva.
# El símbol ha de coincidir amb el que retorna l'API; extract.py ho comprova
# abans de descarregar res.
RESERVES = {
    "USDC":    "D6q6wuQSrifJKZYpR1M8R4YawnLDtDsMmWM1NbBmgJ59",  # cas d'estudi
    "USDT":    "H3t6qZ1JkguCNTi9uzVKqQ7dvt2cum4XiXWom6Gn5e5S",
    "PYUSD":   "2gc9Dm1eB6UgVYFBUN9bWks6Kes9PbWSaPaa9DqyvEiN",
    "USDG":    "ESCkPWKHmgNE7Msf77n9yzqJd5kQVWWGy3o5Mgxhvavp",
    "SOL":     "d4A2prbA2whesmvHaL88BH6Ewn5N4bTSU2Ze8P6Bc4Q",
    "JITOSOL": "EVbyPKrHG6WBfm4dLxLMJpUDY43cCAcHSpV3KYjKsktW",
    "cbBTC":   "37Jk2zkz23vkAYBT66HM2gaqJuNg2nYLsCreQAVt5MWK",
}

# Sèries de FRED: lletres del Tresor dels EUA a 3 mesos (prima de risc, K1.8)
FRED_SERIES = ["DTB3"]

# Inici de l'històric: creació del Main Market (PAC2, apartat 4.2.1)
HISTORY_START = datetime(2023, 10, 1, tzinfo=timezone.utc)

# --- Staging ---
# Carpeta on es desen les respostes originals de l'API (RNF4)
ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"

# Peticions
TIMEOUT = 60          # segons per petició
MAX_RETRIES = 3       # reintents si una petició falla (PAC2, apartat 7.2)
PAUSE = 0.5           # pausa entre peticions per no saturar l'API
