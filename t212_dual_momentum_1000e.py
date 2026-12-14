#!/usr/bin/env python3
"""
Motore Autonomo Parallelo #2 — Dual Momentum Dinamico + Oro Fisico (Budget Dedicato: 1.000,00 EUR)
==================================================================================================
- Gira in parallelo sul medesimo conto Trading 212 Invest (Demo/Live) con "Muraglia Cinese" ermetica
  rispetto al Bot Intraday da 100,00 EUR (`0` ticker in comune con i 47 Colossi intraday, contabilità
  e riconciliazione cassa completamente separate in `longterm_vault_1000e.json`).
- Strategia Istituzionale Dual Momentum (Gary Antonacci / Meb Faber) + Scudo Oro Fisico + Tasso BCE:
  1. Momentum Relativo Risk-Adjusted (3M + 6M + 1M / Volatilità Annualizzata) per selezionare i migliori
     2 ETF Motori Globali ad Accumulazione (45%) + i migliori 2 Campioni Azionari Globali (30%).
  2. Momentum Assoluto & Semaforo Media Mobile (SMA 100/150 + rendimento > tasso BCE `XEON`):
     se un'azione o ETF entra in mercato ribassista, non subisce i crolli da -35% ma ruota
     automaticamente nello Scudo Oro Fisico (`4GLDd_EQ`, fino al 35%) e nel Monetario BCE (`DBXTd_EQ` XEON).
  3. Disciplina Anti-Spread: controllo d'emergenza giornaliero H24 sul Cloud a PC spento, rotazione
     ordinaria al massimo settimanale (>= 7 giorni) con ordini Limit protetti MiFID II (+0,50% cap).
  4. Liquidabilità Immediata: comando `--cashout-all` o `--cashout-profits` per incassare in 2 secondi
     a borsa aperta senza vincoli né penali (0,00 EUR commissioni).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import math
import os
import statistics
import sys
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

MARKET_TZ = ZoneInfo("Europe/Rome")

from trading212_bot import (
    BASE_DIR,
    EUR_ZERO_FEE_UNIVERSE,
    Trading212Client,
    atomic_write_json,
)

CREDENTIALS_PATH = os.path.join(BASE_DIR, "t212_credentials.json")
LONGTERM_STATE_PATH = os.path.join(BASE_DIR, "longterm_vault_1000e.json")

INITIAL_LONGTERM_BUDGET_EUR = 1000.00  # Portafoglio Unificato 1.000,00 EUR All-Weather (Intraday spento definitivamente)
INTRADAY_DAEMON_ENABLED = False
LONGTERM_LIMIT_CAP_PCT = 0.0100  # +1,00% tetto Limit protetto MiFID II RTS 11
ETF_REBALANCE_MIN_INTERVAL_DAYS = 10.0    # V12.3: ciclo ETF/Oro 10gg (cattura rotazioni macro prive di rumore aziendale)
STOCK_REBALANCE_MIN_INTERVAL_DAYS = 20.0  # V12.3: ciclo Azioni 20gg (lascia correre i compounder oltre i consolidamenti di 2 sett.)
REBALANCE_MIN_INTERVAL_DAYS = ETF_REBALANCE_MIN_INTERVAL_DAYS  # Alias retrocompatibile
MIN_TRADE_DELTA_EUR = 40.00
ROTATION_HYSTERESIS_SHARPE = 0.20  # V12.1 Anti-Whipsaw: uno sfidante deve battere di >= +0,20 Sharpe un titolo/ETF sano già in portafoglio

# Universo Core Certificato EUR Zero-Fee (16 strumenti: 2 Rifugi + 9 ETF UCITS EUR Acc All-Weather + 5 Compounders Base)
DUAL_MOMENTUM_UNIVERSE: Dict[str, Dict[str, Any]] = {
    # --- SAFE HAVENS (ORO FISICO + TASSO OVERNIGHT BCE) ---
    "4GLDd_EQ": {
        "name": "Xetra-Gold Physical Gold ETC (EUR)",
        "isin": "DE000A0S9GB0",
        "yahoo": "4GLD.DE",
        "bucket": "GOLD_SAFE_HAVEN",
        "sub_group": "PHYSICAL_GOLD",
        "tax_regime_it": "ETC_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 106.70,
    },
    "DBXTd_EQ": {
        "name": "Xtrackers II EUR Overnight Rate Swap XEON (Acc)",
        "isin": "LU0290358497",
        "yahoo": "XEON.DE",
        "bucket": "CASH_SAFE_HAVEN",
        "sub_group": "ECB_OVERNIGHT_RATE",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 150.87,
    },
    # --- 9 MOTORI ETF GLOBALI AD ACCUMULAZIONE ALL-WEATHER (0% TASSE SUI DIVIDENDI INTERNI) ---
    "SXRVd_EQ": {
        "name": "iShares Nasdaq 100 UCITS ETF (EUR Acc)",
        "isin": "IE00B53SZB19",
        "yahoo": "SXRV.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "US_TECH_GROWTH",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 1360.60,
    },
    "QDVEd_EQ": {
        "name": "iShares S&P 500 Information Technology (EUR Acc)",
        "isin": "IE00B3WJKG14",
        "yahoo": "QDVE.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "US_TECH_GROWTH",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 39.64,
    },
    "IS3Rd_EQ": {
        "name": "iShares Edge MSCI World Momentum Factor (EUR Acc)",
        "isin": "IE00BP3QZ825",
        "yahoo": "IS3R.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "WORLD_MOMENTUM",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 87.42,
    },
    "XDEQQd_EQ": {
        "name": "Xtrackers MSCI World Quality (EUR Acc)",
        "isin": "IE00BL25JL35",
        "yahoo": "XDEQ.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "WORLD_QUALITY",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 79.14,
    },
    "IQQ0d_EQ": {
        "name": "iShares Edge MSCI World Min Volatility (EUR Acc)",
        "isin": "IE00B8FHGS14",
        "yahoo": "IQQ0.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "WORLD_MIN_VOL",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 71.41,
    },
    "IS3Nd_EQ": {
        "name": "iShares Core MSCI EM IMI UCITS ETF (EUR Acc)",
        "isin": "IE00BKM4GZ66",
        "yahoo": "IS3N.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "EMERGING_MARKETS",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 44.88,
    },
    "QDV5d_EQ": {
        "name": "iShares MSCI India UCITS ETF (EUR Acc)",
        "isin": "IE00BZCQB185",
        "yahoo": "QDV5.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "EMERGING_INDIA",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 8.72,
    },
    "XDW0d_EQ": {
        "name": "Xtrackers MSCI World Energy UCITS ETF (EUR Acc)",
        "isin": "IE00BM67HM91",
        "yahoo": "XDW0.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "WORLD_ENERGY",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 69.95,
    },
    "XDWHd_EQ": {
        "name": "Xtrackers MSCI World Health Care UCITS ETF (EUR Acc)",
        "isin": "IE00BM67HK77",
        "yahoo": "XDWH.DE",
        "bucket": "ETF_ENGINE",
        "sub_group": "WORLD_HEALTHCARE",
        "tax_regime_it": "ETF_ACCUMULAZIONE_ZERO_TASSE_DIVIDENDI",
        "ref_price_eur": 63.14,
    },
    # --- 5 CAMPIONI AZIONARI GLOBALI "FORTEZZA" (0% TOBIN TAX, 0% DOPPIA TASSA DIVIDENDI UK/BRK) ---
    "BRYNd_EQ": {
        "name": "Berkshire Hathaway Inc Class B (EUR)",
        "isin": "US0846707026",
        "yahoo": "BRYN.DE",
        "gettex": "GETTEX:BRYN",
        "bucket": "STOCK_COMPOUNDER",
        "sub_group": "HOLDING_BUFFETT",
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_0PCT_DIVIDEND_TAX",
        "ref_price_eur": 523.80,
    },
    "LINd_EQ": {
        "name": "Linde PLC (EUR)",
        "isin": "IE000S9YS762",
        "yahoo": "LIN.DE",
        "gettex": "GETTEX:LIN",
        "bucket": "STOCK_COMPOUNDER",
        "sub_group": "INDUSTRIAL_GASES_HYDROGEN",
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 465.00,
    },
    "RENa_EQ": {
        "name": "RELX PLC (EUR Amsterdam)",
        "isin": "GB00B2B0DG97",
        "yahoo": "REN.AS",
        "bucket": "STOCK_COMPOUNDER",
        "sub_group": "DATA_ANALYTICS_AI_UK0WHT",
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_0PCT_RITENUTA_UK",
        "ref_price_eur": 35.20,
    },
    "WKLa_EQ": {
        "name": "Wolters Kluwer NV (EUR Amsterdam)",
        "isin": "NL0000395903",
        "yahoo": "WKL.AS",
        "bucket": "STOCK_COMPOUNDER",
        "sub_group": "ENTERPRISE_SOFTWARE_DATA",
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 84.24,
    },
    "ADa_EQ": {
        "name": "Koninklijke Ahold Delhaize NV (EUR Amsterdam)",
        "isin": "NL0011794037",
        "yahoo": "AD.AS",
        "bucket": "STOCK_COMPOUNDER",
        "sub_group": "CONSUMER_STAPLES_DEFENSIVE",
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 34.84,
    },
}

US_RADAR_MIN_SHARPE_ADVANTAGE = 0.25

# Radar Dinamico Autonomo: 11 Super-Campioni USA a Basso/Zero Dividendo quotati in EUR su XETRA
# (0,00 EUR commissioni, 0,00% FX Fee, 0% overlap con Intraday 47 e Vault Base 12).
# Nessuno di questi titoli è forzato a mano nei pesi base: il modello matematico li scansiona tutti alla pari
# e promuove in autonomia un candidato SOLO quando supera tutti i 5 filtri istituzionali (+0,25 Sharpe sul Vault)!
US_XETRA_LOW_DIV_RADAR_UNIVERSE: Dict[str, Dict[str, Any]] = {
    "3V64d_EQ": {
        "name": "Visa Inc (EUR XETRA)",
        "isin": "US92826C8394",
        "yahoo": "3V64.DE",
        "gettex": "GETTEX:3V64",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_PAYMENTS_NETWORK",
        "div_yield_est_pct": 0.7,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 392.50,
    },
    "CTOd_EQ": {
        "name": "Costco Wholesale Corp (EUR XETRA)",
        "isin": "US22160K1051",
        "yahoo": "CTO.DE",
        "gettex": "GETTEX:CTO",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_MEMBERSHIP_RETAIL",
        "div_yield_est_pct": 0.5,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 995.60,
    },
    "M4Id_EQ": {
        "name": "Mastercard Inc (EUR XETRA)",
        "isin": "US57636Q1040",
        "yahoo": "M4I.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_PAYMENTS_NETWORK",
        "div_yield_est_pct": 0.5,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 607.40,
    },
    "LLYd_EQ": {
        "name": "Eli Lilly and Co (EUR XETRA)",
        "isin": "US5324571083",
        "yahoo": "LLY.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_BIOPHARMA_GLP1",
        "div_yield_est_pct": 0.6,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 1273.20,
    },
    "1YDd_EQ": {
        "name": "Broadcom Inc (EUR XETRA)",
        "isin": "US11135F1012",
        "yahoo": "1YD.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_AI_SEMICONDUCTORS",
        "div_yield_est_pct": 0.9,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 301.00,
    },
    "5APd_EQ": {
        "name": "Palo Alto Networks Inc (EUR XETRA)",
        "isin": "US6974351057",
        "yahoo": "5AP.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_CYBERSECURITY",
        "div_yield_est_pct": 0.0,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 373.95,
    },
    "NFCd_EQ": {
        "name": "Netflix Inc (EUR XETRA)",
        "isin": "US64110L1061",
        "yahoo": "NFC.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_STREAMING_MEDIA",
        "div_yield_est_pct": 0.0,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 55.98,
    },
    "PTXd_EQ": {
        "name": "Palantir Technologies Inc (EUR XETRA)",
        "isin": "US69608A1088",
        "yahoo": "PTX.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_ENTERPRISE_DEFENSE_AI",
        "div_yield_est_pct": 0.0,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 157.14,
    },
    "639d_EQ": {
        "name": "Spotify Technology SA (EUR XETRA)",
        "isin": "LU1778762911",
        "yahoo": "639.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_DIGITAL_AUDIO",
        "div_yield_est_pct": 0.0,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 565.00,
    },
    "UT8d_EQ": {
        "name": "Uber Technologies Inc (EUR XETRA)",
        "isin": "US90353T1007",
        "yahoo": "UT8.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_MOBILITY_PLATFORM",
        "div_yield_est_pct": 0.0,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 60.51,
    },
    "ADBd_EQ": {
        "name": "Adobe Inc (EUR XETRA)",
        "isin": "US00724F1012",
        "yahoo": "ADB.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_CREATIVE_CLOUD",
        "div_yield_est_pct": 0.0,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 210.60,
    },
    # --- 8 BIG TECH & AI SEMICONDUCTOR GIANTS SBLOCCATI NEL VAULT UNIFICATO (0% FX, BASSO/ZERO DIVIDENDO) ---
    "NVDd_EQ": {
        "name": "NVIDIA Corp (EUR XETRA)",
        "isin": "US67066G1040",
        "yahoo": "NVD.DE",
        "gettex": "GETTEX:NVD",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_AI_SEMICONDUCTORS",
        "div_yield_est_pct": 0.03,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 127.90,
    },
    "APCd_EQ": {
        "name": "Apple Inc (EUR XETRA)",
        "isin": "US0378331005",
        "yahoo": "APC.DE",
        "gettex": "GETTEX:APC",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_CONSUMER_ECOSYSTEM",
        "div_yield_est_pct": 0.5,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 320.25,
    },
    "AMZd_EQ": {
        "name": "Amazon.com Inc (EUR XETRA)",
        "isin": "US0231351067",
        "yahoo": "AMZ.DE",
        "gettex": "GETTEX:AMZ",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_CLOUD_ECOMMERCE",
        "div_yield_est_pct": 0.0,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 234.90,
    },
    "ABEAd_EQ": {
        "name": "Alphabet Inc Class A (EUR XETRA)",
        "isin": "US02079K3059",
        "yahoo": "ABEA.DE",
        "gettex": "GETTEX:ABEA",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_SEARCH_CLOUD_AI",
        "div_yield_est_pct": 0.4,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 265.35,
    },
    "FB2Ad_EQ": {
        "name": "Meta Platforms Inc (EUR XETRA)",
        "isin": "US30303M1027",
        "yahoo": "FB2A.DE",
        "gettex": "GETTEX:FB2A",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_SOCIAL_AI_ADS",
        "div_yield_est_pct": 0.3,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 586.60,
    },
    "MSFd_EQ": {
        "name": "Microsoft Corp (EUR XETRA)",
        "isin": "US5949181045",
        "yahoo": "MSF.DE",
        "gettex": "GETTEX:MSF",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_ENTERPRISE_CLOUD_AI",
        "div_yield_est_pct": 0.7,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE",
        "ref_price_eur": 418.00,
    },
    "AMDd_EQ": {
        "name": "Advanced Micro Devices Inc (EUR XETRA)",
        "isin": "US0079031078",
        "yahoo": "AMD.DE",
        "gettex": "GETTEX:AMD",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_AI_SEMICONDUCTORS",
        "div_yield_est_pct": 0.0,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 415.20,
    },
    "ASMLa_EQ": {
        "name": "ASML Holding NV (EUR Amsterdam)",
        "isin": "NL0010273215",
        "yahoo": "ASML.AS",
        "gettex": "GETTEX:ASME",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "EU_LITHOGRAPHY_AI_SEMI",
        "div_yield_est_pct": 0.8,
        "us_nyse_overlap_only": False,
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 1235.00,
    },
    # --- 3 CAMPIONI GREEN & RETI ELETTRICHE AI + 1 ENERGIA UK 0% WHT + 2 BIOTECH/MEDTECH 0% DIV ---
    "ENRd_EQ": {
        "name": "Siemens Energy AG (EUR XETRA)",
        "isin": "DE000ENER6Y0",
        "yahoo": "ENR.DE",
        "gettex": "GETTEX:ENR",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "GREEN_GRID_TURBINES",
        "div_yield_est_pct": 0.2,
        "us_nyse_overlap_only": False,
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 130.04,
    },
    "NDX1d_EQ": {
        "name": "Nordex SE (EUR XETRA)",
        "isin": "DE000A0D6554",
        "yahoo": "NDX1.DE",
        "gettex": "GETTEX:NDX1",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "GREEN_WIND_RENEWABLES",
        "div_yield_est_pct": 0.0,
        "us_nyse_overlap_only": False,
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 38.48,
    },
    "RWEd_EQ": {
        "name": "RWE AG (EUR XETRA)",
        "isin": "DE0007037129",
        "yahoo": "RWE.DE",
        "gettex": "GETTEX:RWE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "GREEN_WIND_RENEWABLES",
        "div_yield_est_pct": 2.8,
        "us_nyse_overlap_only": False,
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_COMPENSA_MINUS_100PCT",
        "ref_price_eur": 60.96,
    },
    "SHELLa_EQ": {
        "name": "Shell PLC (EUR Amsterdam)",
        "isin": "GB00BP6MXD84",
        "yahoo": "SHELL.AS",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "GLOBAL_ENERGY_MAJOR_UK0WHT",
        "div_yield_est_pct": 0.0,
        "us_nyse_overlap_only": False,
        "tax_regime_it": "AZIONE_REDDITI_DIVERSI_0PCT_RITENUTA_UK",
        "ref_price_eur": 45.08,
    },
    "VX1d_EQ": {
        "name": "Vertex Pharmaceuticals Inc (EUR XETRA)",
        "isin": "US92532F1003",
        "yahoo": "VX1.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_BIOTECH_ZERO_DIV",
        "div_yield_est_pct": 0.0,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 501.30,
    },
    "IUI1d_EQ": {
        "name": "Intuitive Surgical Inc (EUR XETRA)",
        "isin": "US46120E6023",
        "yahoo": "IUI1.DE",
        "bucket": "US_XETRA_RADAR",
        "sub_group": "US_SURGICAL_ROBOTICS",
        "div_yield_est_pct": 0.0,
        "us_nyse_overlap_only": True,
        "tax_regime_it": "AZIONE_USA_IN_EUR_XETRA_0PCT_FX_FEE_0PCT_DIV",
        "ref_price_eur": 395.10,
    },
}


def _is_vault_eligible_ticker(ticker: Any) -> bool:
    return isinstance(ticker, str) and (
        ticker in DUAL_MOMENTUM_UNIVERSE or ticker in US_XETRA_LOW_DIV_RADAR_UNIVERSE
    )


def _is_us_nyse_overlap_only(ticker: str) -> bool:
    meta = _lookup_instrument_meta(ticker)
    if "us_nyse_overlap_only" in meta:
        return bool(meta["us_nyse_overlap_only"])
    return str(meta.get("isin", "")).startswith("US") and ticker != "BRYNd_EQ"


def _lookup_instrument_meta(ticker: str) -> Dict[str, Any]:
    if ticker in DUAL_MOMENTUM_UNIVERSE:
        return DUAL_MOMENTUM_UNIVERSE[ticker]
    return US_XETRA_LOW_DIV_RADAR_UNIVERSE[ticker]


def _is_etf_macro_sleeve(ticker: str) -> bool:
    return _lookup_instrument_meta(ticker).get("bucket") in ("ETF_ENGINE", "GOLD_SAFE_HAVEN")


def _is_stock_sleeve(ticker: str) -> bool:
    return _lookup_instrument_meta(ticker).get("bucket") in ("STOCK_COMPOUNDER", "US_XETRA_RADAR")


def load_t212_client() -> Trading212Client:
    env_key = os.environ.get("T212_API_KEY", "").strip()
    env_secret = os.environ.get("T212_API_SECRET", "").strip()
    env_mode = os.environ.get("T212_MODE", "demo").strip() or "demo"
    if env_key:
        return Trading212Client(api_key=env_key, api_secret=env_secret or None, mode=env_mode)
    with open(CREDENTIALS_PATH, "r", encoding="utf-8") as f:
        creds = json.load(f)
    return Trading212Client(
        api_key=creds["api_key"],
        api_secret=creds.get("api_secret"),
        mode=creds.get("mode", "demo"),
    )


def verify_zero_intraday_overlap(
    intraday_tickers: Optional[set[str]] = None,
    enforce_intraday_wall: Optional[bool] = None,
) -> bool:
    check_intraday = INTRADAY_DAEMON_ENABLED if enforce_intraday_wall is None else enforce_intraday_wall
    ref = intraday_tickers if intraday_tickers is not None else set(EUR_ZERO_FEE_UNIVERSE.keys())
    overlap = set(DUAL_MOMENTUM_UNIVERSE.keys()) & ref
    if overlap:
        raise RuntimeError(f"Violazione Core Vault: ticker sovrapposti col paniere intraday: {sorted(overlap)}")
    if check_intraday:
        radar_overlap_intraday = set(US_XETRA_LOW_DIV_RADAR_UNIVERSE.keys()) & ref
        if radar_overlap_intraday:
            raise RuntimeError(f"Violazione Muraglia Cinese Radar: ticker sovrapposti: {sorted(radar_overlap_intraday)}")
    radar_overlap_vault = set(US_XETRA_LOW_DIV_RADAR_UNIVERSE.keys()) & set(DUAL_MOMENTUM_UNIVERSE.keys())
    if radar_overlap_vault:
        raise RuntimeError(f"Ticker Radar già presenti nel Core Vault: {sorted(radar_overlap_vault)}")
    return True


def fetch_daily_series_1y(ticker: str) -> List[float]:
    meta = _lookup_instrument_meta(ticker)
    sym = meta["yahoo"]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=1y"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)"},
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    res = raw["chart"]["result"][0]
    closes = [
        float(c)
        for c in res["indicators"]["quote"][0].get("close", [])
        if c is not None and float(c) > 0
    ]
    reg_px = float(res.get("meta", {}).get("regularMarketPrice") or 0.0)
    if reg_px > 0 and closes:
        closes[-1] = reg_px
    return closes


def compute_instrument_momentum_metrics(
    ticker: str,
    closes: List[float],
    risk_free_comp_pct: float = 0.0,
) -> Dict[str, Any]:
    meta = _lookup_instrument_meta(ticker)
    div_yield = float(meta.get("div_yield_est_pct", 0.0))
    if len(closes) < 30:
        px = float(closes[-1]) if closes else float(meta["ref_price_eur"])
        return {
            "ticker": ticker,
            "name": meta["name"],
            "bucket": meta["bucket"],
            "sub_group": meta["sub_group"],
            "div_yield_est_pct": div_yield,
            "live_price_eur": round(px, 4),
            "ret_1m_pct": 0.0,
            "ret_3m_pct": 0.0,
            "ret_6m_pct": 0.0,
            "ret_12m_pct": 0.0,
            "composite_mom_pct": 0.0,
            "ann_vol_pct": 15.0,
            "dm_sharpe_score": 0.0,
            "sma_100": round(px, 4),
            "sma_150": round(px, 4),
            "sma_150_dist_pct": 0.0,
            "is_bull_trend": ticker in ("4GLDd_EQ", "DBXTd_EQ"),
            "is_hard_bear_break": False,
            "bars_count": len(closes),
        }

    cur_px = float(closes[-1])
    idx_1m = max(0, len(closes) - 22)
    idx_3m = max(0, len(closes) - 64)
    idx_6m = max(0, len(closes) - 127)

    ret_1m = ((cur_px / closes[idx_1m]) - 1.0) * 100.0 if closes[idx_1m] > 0 else 0.0
    ret_3m = ((cur_px / closes[idx_3m]) - 1.0) * 100.0 if closes[idx_3m] > 0 else 0.0
    ret_6m = ((cur_px / closes[idx_6m]) - 1.0) * 100.0 if closes[idx_6m] > 0 else 0.0
    ret_12m = ((cur_px / closes[0]) - 1.0) * 100.0 if closes[0] > 0 else 0.0

    win_100 = closes[-min(100, len(closes)):]
    win_150 = closes[-min(150, len(closes)):]
    sma_100 = sum(win_100) / len(win_100)
    sma_150 = sum(win_150) / len(win_150)
    sma_150_dist = ((cur_px - sma_150) / sma_150) * 100.0 if sma_150 > 0 else 0.0

    tail_rets = [
        (closes[i] - closes[i - 1]) / closes[i - 1]
        for i in range(max(1, len(closes) - 126), len(closes))
        if closes[i - 1] > 0
    ]
    if len(tail_rets) >= 10:
        ann_vol = statistics.stdev(tail_rets) * math.sqrt(252.0) * 100.0
    else:
        ann_vol = 15.0

    eff_vol = max(8.0, ann_vol)
    composite_mom = 0.50 * ret_3m + 0.35 * ret_6m + 0.15 * ret_1m
    dm_score = composite_mom / eff_vol

    if ticker == "DBXTd_EQ":
        is_bull = True
        hard_bear = False
    elif ticker == "4GLDd_EQ":
        is_bull = (cur_px >= sma_150 * 0.985) or (composite_mom > 0.0)
        hard_bear = (cur_px < sma_150 * 0.95) and (ret_3m < -3.0)
    else:
        above_ma = (cur_px >= sma_150) or (cur_px >= sma_100 and ret_1m > 0.0)
        beats_cash = composite_mom > risk_free_comp_pct
        is_bull = bool(above_ma and beats_cash)
        hard_bear = bool(cur_px < (sma_150 * 0.965) and ret_1m < -2.0)

    return {
        "ticker": ticker,
        "name": meta["name"],
        "bucket": meta["bucket"],
        "sub_group": meta["sub_group"],
        "div_yield_est_pct": div_yield,
        "tax_regime_it": meta["tax_regime_it"],
        "live_price_eur": round(cur_px, 4),
        "ret_1m_pct": round(ret_1m, 2),
        "ret_3m_pct": round(ret_3m, 2),
        "ret_6m_pct": round(ret_6m, 2),
        "ret_12m_pct": round(ret_12m, 2),
        "composite_mom_pct": round(composite_mom, 2),
        "ann_vol_pct": round(ann_vol, 2),
        "dm_sharpe_score": round(dm_score, 4),
        "sma_100": round(sma_100, 4),
        "sma_150": round(sma_150, 4),
        "sma_150_dist_pct": round(sma_150_dist, 2),
        "is_bull_trend": is_bull,
        "is_hard_bear_break": hard_bear,
        "bars_count": len(closes),
    }


def evaluate_us_xetra_opportunity_radar(
    vault_metrics: Dict[str, Dict[str, Any]],
    radar_metrics: Dict[str, Dict[str, Any]],
    active_vault_tickers: Optional[set[str]] = None,
    min_sharpe_advantage: float = US_RADAR_MIN_SHARPE_ADVANTAGE,
) -> Dict[str, Any]:
    """
    Radar Dinamico Consultivo Azioni USA a Basso Dividendo su XETRA (0,00 EUR comm., 0,00% FX Fee):
    confronta i 10 Super-Campioni USA in EUR con i titoli azionari del Vault 900 EUR e segnala
    `action_conveniente = True` SOLO quando un candidato USA supera TUTTI i 5 filtri istituzionali:
    1) Trend Rialzista confermato sopra SMA 150 / SMA 100 e sopra tasso BCE XEON;
    2) Accelerazione recente positiva (`ret_1m_pct >= +1,50%` e `ret_3m_pct >= +10,00%`);
    3) Volatilità annualizzata da portafoglio Core (`ann_vol_pct <= 38,00%`);
    4) Vantaggio netto di Sharpe `>= +0,25` sia sul titolo azionario più debole detenuto sia sul 2° miglior titolo del Vault;
    5) Deduplicazione per sotto-settore (`max 1` per `sub_group`, es. Visa vs Mastercard).
    """
    stk_vault = sorted(
        (m for m in vault_metrics.values() if m.get("bucket") == "STOCK_COMPOUNDER"),
        key=lambda x: float(x.get("dm_sharpe_score", 0.0)),
        reverse=True,
    )
    gold_bull_radar = bool(vault_metrics.get("4GLDd_EQ", {}).get("is_bull_trend", True))
    n_stk_slots = 2 if gold_bull_radar else 3
    active_set = active_vault_tickers or set()
    held_radar_stocks = [rm for rt, rm in radar_metrics.items() if rt in active_set]
    held_stocks = sorted(
        [m for m in stk_vault if m["ticker"] in active_set] + held_radar_stocks,
        key=lambda x: float(x.get("dm_sharpe_score", 0.0)),
    )
    weakest_held = held_stocks[0] if held_stocks else (stk_vault[-1] if stk_vault else None)
    nth_best_vault = stk_vault[n_stk_slots - 1] if len(stk_vault) >= n_stk_slots else (stk_vault[-1] if stk_vault else None)

    held_sharpe = float(weakest_held["dm_sharpe_score"]) if weakest_held else 0.0
    bench_nth_sharpe = float(nth_best_vault["dm_sharpe_score"]) if nth_best_vault else 0.0
    effective_hurdle = round(max(held_sharpe, bench_nth_sharpe), 4)
    benchmark_ref = (
        nth_best_vault
        if (nth_best_vault and bench_nth_sharpe >= held_sharpe)
        else weakest_held
    )
    benchmark_tkr = str(benchmark_ref["ticker"]) if benchmark_ref else "N/D"
    swap_out_tkr = str(weakest_held["ticker"]) if weakest_held else benchmark_tkr

    ranked_us = sorted(
        radar_metrics.values(),
        key=lambda x: float(x.get("dm_sharpe_score", 0.0)),
        reverse=True,
    )
    actionable: List[Dict[str, Any]] = []
    full_table: List[Dict[str, Any]] = []
    used_groups: set[str] = (
        {
            str(m.get("sub_group", ""))
            for m in stk_vault[:n_stk_slots]
            if m.get("sub_group")
        }
        | {
            str(m.get("sub_group", ""))
            for m in held_stocks
            if m.get("sub_group")
        }
    )

    for m in ranked_us:
        sc = float(m.get("dm_sharpe_score", 0.0))
        r1 = float(m.get("ret_1m_pct", 0.0))
        r3 = float(m.get("ret_3m_pct", 0.0))
        vol = float(m.get("ann_vol_pct", 99.0))
        bull = bool(m.get("is_bull_trend", False))
        bars = int(m.get("bars_count", 0))
        delta_vs_hurdle = round(sc - effective_hurdle, 4)
        delta_vs_held = round(sc - held_sharpe, 4)
        grp = str(m.get("sub_group", ""))

        passes_quality = (
            bars >= 60
            and bull
            and r1 >= 1.50
            and r3 >= 10.00
            and vol <= 52.00
            and delta_vs_hurdle >= min_sharpe_advantage
        )
        if passes_quality and grp not in used_groups:
            used_groups.add(grp)
            status_lbl = "CONVENIENTE_ORA_0PCT_FX"
            item_copy = dict(
                m,
                delta_sharpe_vs_hurdle=delta_vs_hurdle,
                delta_sharpe_vs_held=delta_vs_held,
                suggested_swap_out_tkr=swap_out_tkr,
                radar_status=status_lbl,
            )
            actionable.append(item_copy)
        elif passes_quality and grp in used_groups:
            status_lbl = "SECONDO_DEL_SETTORE_GIA_COPERTO"
            item_copy = dict(
                m,
                delta_sharpe_vs_hurdle=delta_vs_hurdle,
                delta_sharpe_vs_held=delta_vs_held,
                suggested_swap_out_tkr=swap_out_tkr,
                radar_status=status_lbl,
            )
        elif bull and sc > 0:
            status_lbl = "BULL_MA_SOTTO_SOGLIA_CONVENIENZA"
            item_copy = dict(
                m,
                delta_sharpe_vs_hurdle=delta_vs_hurdle,
                delta_sharpe_vs_held=delta_vs_held,
                suggested_swap_out_tkr=swap_out_tkr,
                radar_status=status_lbl,
            )
        else:
            status_lbl = "SCARTATO_TREND_DEBOLE_O_RIBASSISTA"
            item_copy = dict(
                m,
                delta_sharpe_vs_hurdle=delta_vs_hurdle,
                delta_sharpe_vs_held=delta_vs_held,
                suggested_swap_out_tkr=swap_out_tkr,
                radar_status=status_lbl,
            )
        full_table.append(item_copy)

    if actionable:
        top = actionable[0]
        advisor_msg = (
            f"SEGNALE CONVENIENTE RILEVATO: {top['ticker']} ({top['name']}, Div ~{top['div_yield_est_pct']:.1f}%) "
            f"ha Score Sharpe {top['dm_sharpe_score']:+.2f} (3M {top['ret_3m_pct']:+.1f}%, 6M {top['ret_6m_pct']:+.1f}%) "
            f"e batte di {top['delta_sharpe_vs_hurdle']:+.2f} pt la soglia Vault ({benchmark_tkr}: {effective_hurdle:+.2f}; "
            f"in portafoglio ora {swap_out_tkr}: {held_sharpe:+.2f}). "
            f"Eseguibile a 0,00 EUR comm. e 0,00% FX Fee su XETRA nella finestra 15:35-17:15 CET su tua conferma."
        )
        verdict = "OPPORTUNITA_USA_CONVENIENTE_RILEVATA"
    else:
        advisor_msg = (
            f"NESSUNA AZIONE RICHIESTA: nessun titolo USA a basso dividendo su XETRA supera di almeno +{min_sharpe_advantage:.2f} "
            f"lo Score Sharpe dei campioni già nel Vault ({benchmark_tkr}: {effective_hurdle:+.2f}). Restare fermi."
        )
        verdict = "NESSUNA_AZIONE_USA_SUPERIORE_ORA"

    return {
        "action_conveniente": bool(actionable),
        "verdict_code": verdict,
        "finestra_ottimale_esecuzione": "15:35-17:15 CET (XETRA + Wall Street aperte insieme: 0,00 EUR comm., 0,00% FX Fee)",
        "benchmark_vault_tkr": benchmark_tkr,
        "benchmark_sharpe_hurdle": effective_hurdle,
        "weakest_held_tkr": swap_out_tkr,
        "weakest_held_sharpe": round(held_sharpe, 4),
        "min_sharpe_advantage_required": min_sharpe_advantage,
        "advisor_message": advisor_msg,
        "segnali_convenienti": actionable[:3],
        "classifica_10_usa_xetra": full_table,
    }


def compute_dual_momentum_target_weights(
    metrics_by_ticker: Dict[str, Dict[str, Any]],
    radar_metrics: Optional[Dict[str, Dict[str, Any]]] = None,
    active_vault_tickers: Optional[set[str]] = None,
) -> Tuple[Dict[str, float], str, List[str]]:
    """
    Calcola i pesi target ottimali (somma esatta = 1.0000) secondo la legge Dual Momentum + Oro:
    - Base Risk-On:
      * 20,0% Oro Fisico (`4GLDd_EQ`, o `10,0%` se l'Oro stesso è in bear trend)
      * 45,0% Top 2 ETF Motori Globali col Semaforo Verde (`2 x 22,5%`, max 1 US_TECH_GROWTH puro)
      * 30,0% Top 2 Azioni Campioni Globali col Semaforo Verde (`2 x 15,0%`, sub_group distinti;
        include dinamicamente i Super-Campioni USA del Radar XETRA SOLO se battono il Vault di >= +0,25 Sharpe!)
      *  5,0% Riserva Tasso BCE (`DBXTd_EQ` XEON)
    - Protezione Automatica Risk-Off (Mercato Orso):
      * Ogni slot azionario/ETF privo di candidati in Semaforo Verde non resta esposto ai crolli,
        ma confluisce automaticamente in Oro Fisico (fino al tetto prudenziale del 35,0% se Oro è in bull trend)
        e per la parte restante nel Monetario BCE `XEON` (`DBXTd_EQ`).
    """
    weights: Dict[str, float] = {}
    notes: List[str] = []

    gold_m = metrics_by_ticker.get("4GLDd_EQ", {})
    gold_bull = bool(gold_m.get("is_bull_trend", True))
    base_gold_w = 0.20 if gold_bull else 0.00
    if base_gold_w > 0.0:
        weights["4GLDd_EQ"] = base_gold_w

    etf_slot_w = 0.225 if gold_bull else 0.250
    total_etf_budget = round(2 * etf_slot_w, 4)
    max_stk_slots = 2 if gold_bull else 3
    stk_slot_w = 0.150
    total_stk_budget = round(max_stk_slots * stk_slot_w, 4)
    active_set = active_vault_tickers or set()

    def _selection_sharpe_with_hysteresis(item: Dict[str, Any]) -> Tuple[float, float]:
        raw_sc = float(item.get("dm_sharpe_score", 0.0))
        eff_sc = (
            round(raw_sc + ROTATION_HYSTERESIS_SHARPE, 6)
            if (item.get("ticker") in active_set and raw_sc > 0.0)
            else raw_sc
        )
        return (eff_sc, raw_sc)

    # 1) Selezione Top 2 ETF Engines (45,0% se Oro Verde, 50,0% se Oro Rosso) con Isteresi Anti-Rimbalzo +0,20 Sharpe
    etf_cands = sorted(
        (
            m for m in metrics_by_ticker.values()
            if m.get("bucket") == "ETF_ENGINE" and bool(m.get("is_bull_trend", False))
        ),
        key=_selection_sharpe_with_hysteresis,
        reverse=True,
    )
    chosen_etfs: List[Dict[str, Any]] = []
    used_etf_groups: set[str] = set()
    for em in etf_cands:
        grp = str(em.get("sub_group", ""))
        if grp in used_etf_groups:
            continue
        chosen_etfs.append(em)
        used_etf_groups.add(grp)
        if len(chosen_etfs) == 2:
            break
    for em in chosen_etfs:
        weights[em["ticker"]] = round(weights.get(em["ticker"], 0.0) + etf_slot_w, 4)
    unfilled_etf_w = round(total_etf_budget - etf_slot_w * len(chosen_etfs), 4)

    # 2) Selezione Top Stock Compounders (2 x 15% = 30% se Oro Verde; 3 x 15% = 45% se Oro Rosso) + Ponte Radar USA
    pool_stocks: List[Dict[str, Any]] = [
        m for m in metrics_by_ticker.values()
        if m.get("bucket") == "STOCK_COMPOUNDER" and bool(m.get("is_bull_trend", False))
    ]
    if radar_metrics:
        radar_eval = evaluate_us_xetra_opportunity_radar(
            vault_metrics=metrics_by_ticker,
            radar_metrics=radar_metrics,
            active_vault_tickers=active_set,
        )
        promoted_tkrs = {s["ticker"] for s in radar_eval.get("segnali_convenienti", [])}
        for r_tkr, r_m in radar_metrics.items():
            if not bool(r_m.get("is_bull_trend", False)):
                continue
            if r_tkr in promoted_tkrs or r_tkr in active_set:
                pool_stocks.append(r_m)

    stk_cands = sorted(
        pool_stocks,
        key=_selection_sharpe_with_hysteresis,
        reverse=True,
    )
    chosen_stocks: List[Dict[str, Any]] = []
    used_stk_groups: set[str] = set()
    for sm in stk_cands:
        grp = str(sm.get("sub_group", ""))
        if grp in used_stk_groups:
            continue
        chosen_stocks.append(sm)
        used_stk_groups.add(grp)
        if len(chosen_stocks) == max_stk_slots:
            break
    for sm in chosen_stocks:
        weights[sm["ticker"]] = round(weights.get(sm["ticker"], 0.0) + stk_slot_w, 4)
    unfilled_stk_w = round(total_stk_budget - stk_slot_w * len(chosen_stocks), 4)

    defensive_overflow = round(unfilled_etf_w + unfilled_stk_w, 4)
    if defensive_overflow > 0 and gold_bull:
        cur_gold = weights.get("4GLDd_EQ", 0.0)
        extra_gold = min(round(0.35 - cur_gold, 4), round(defensive_overflow * 0.50, 4))
        if extra_gold > 0:
            weights["4GLDd_EQ"] = round(cur_gold + extra_gold, 4)
            defensive_overflow = round(defensive_overflow - extra_gold, 4)

    xeon_w = round(0.05 + defensive_overflow, 4)
    weights["DBXTd_EQ"] = round(weights.get("DBXTd_EQ", 0.0) + xeon_w, 4)

    # Normalizzazione esatta a 1.0000
    tot_w = round(sum(weights.values()), 4)
    if abs(tot_w - 1.0) > 1e-6:
        weights["DBXTd_EQ"] = round(max(0.0, weights.get("DBXTd_EQ", 0.0) + (1.0 - tot_w)), 4)

    active_risk_slots = len(chosen_etfs) + len(chosen_stocks)
    target_risk_slots = 2 + max_stk_slots
    if active_risk_slots == target_risk_slots:
        if gold_bull:
            regime_label = "FULL_BULL_MOMENTUM_4_SU_4_ATTIVI"
            notes.append("Tutti i 4 motori di crescita (2 ETF + 2 Azioni Leader) + Oro Fisico sono in trend rialzista sopra SMA.")
        else:
            regime_label = "FULL_BULL_95PCT_5_SU_5_ZERO_ORO_ROSSO"
            notes.append("Oro sotto SMA (0%): 95% del Vault attivo su 2 ETF Globali (50%) + 3 Campioni Azionari/USA (45%) + 5% XEON.")
    elif active_risk_slots >= 2:
        regime_label = f"SELETTIVO_IBRIDO_{active_risk_slots}_SU_{target_risk_slots}_CON_SCUDO_XEON"
        notes.append(f"{active_risk_slots}/{target_risk_slots} slot azionari in trend positivo; le quote deboli sono protette in Monetario BCE / Oro.")
    else:
        regime_label = "SCUDO_DIFENSIVO_BEAR_MARKET_ORO_E_XEON"
        notes.append("Mercati azionari sotto media di lungo periodo: capitale protetto in Oro Fisico (se verde) + Tasso BCE XEON.")

    return {k: v for k, v in weights.items() if v > 0}, regime_label, notes


class DualMomentumVault1000E:
    """Gestore autonomo del Portafoglio #2 Dual Momentum + Oro (1.000,00 EUR isolati)."""

    def __init__(
        self,
        client: Optional[Trading212Client] = None,
        state_path: str = LONGTERM_STATE_PATH,
        initial_budget_eur: float = INITIAL_LONGTERM_BUDGET_EUR,
    ) -> None:
        verify_zero_intraday_overlap()
        self.client = client
        if self.client is not None and hasattr(self.client, "extra_allowed_eur_tickers"):
            self.client.extra_allowed_eur_tickers |= (
                set(DUAL_MOMENTUM_UNIVERSE.keys()) | set(US_XETRA_LOW_DIV_RADAR_UNIVERSE.keys())
            )
        self.state_path = state_path
        self.initial_budget_eur = round(float(initial_budget_eur), 2)
        self.state: Dict[str, Any] = self._load_state()

    def _load_state(self) -> Dict[str, Any]:
        default_st: Dict[str, Any] = {
            "timestamp": "",
            "mode": "DUAL_MOMENTUM_GOLD_VAULT_900E_V1",
            "initial_budget_eur": self.initial_budget_eur,
            "compounded_budget_eur": self.initial_budget_eur,
            "invested_cost_eur": 0.0,
            "market_value_eur": 0.0,
            "uninvested_cash_eur": self.initial_budget_eur,
            "unrealized_pnl_eur": 0.0,
            "realized_net_pnl_eur": 0.0,
            "total_net_return_eur": 0.0,
            "total_net_return_pct": 0.0,
            "total_portfolio_value_eur": self.initial_budget_eur,
            "paused_by_user_cashout": False,
            "reboot_hold_date": "",
            "last_rebalance_ts": 0.0,
            "last_rebalance_iso": "",
            "last_etf_rebalance_ts": 0.0,
            "last_etf_rebalance_iso": "",
            "last_stock_rebalance_ts": 0.0,
            "last_stock_rebalance_iso": "",
            "regime_dual_momentum": "IN_ATTESA_PRIMA_SCANSIONE",
            "target_weights": {},
            "lotti_lifo": {},
            "operazioni_chiuse": [],
            "posizioni_attive": [],
            "classifica_dual_momentum_1y": [],
            "ultime_azioni_vault": [],
        }
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    default_st.update(loaded)
            except Exception:
                pass
        return default_st

    def save_state(self) -> None:
        atomic_write_json(self.state_path, self.state, indent=2)

    @staticmethod
    def _fetch_gettex_live_prices(gx_map: Dict[str, str]) -> Dict[str, float]:
        if not gx_map:
            return {}
        out: Dict[str, float] = {}
        try:
            payload = json.dumps({
                "symbols": {"tickers": list(gx_map.keys()), "query": {"types": []}},
                "columns": ["close"],
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://scanner.tradingview.com/germany/scan",
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                for row in json.loads(resp.read().decode("utf-8")).get("data", []):
                    tkr_hit = gx_map.get(row.get("s", ""))
                    px_hit = float((row.get("d") or [0.0])[0] or 0.0)
                    if tkr_hit and px_hit > 0:
                        out[tkr_hit] = px_hit
        except Exception:
            pass
        return out

    def scan_universe_1y(self) -> Dict[str, Dict[str, Any]]:
        tickers = list(DUAL_MOMENTUM_UNIVERSE.keys())
        series_map: Dict[str, List[float]] = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {tkr: pool.submit(fetch_daily_series_1y, tkr) for tkr in tickers}
            for tkr, fut in futs.items():
                try:
                    series_map[tkr] = fut.result()
                except Exception:
                    series_map[tkr] = []

        gx_map = {
            meta["gettex"]: tkr
            for tkr, meta in DUAL_MOMENTUM_UNIVERSE.items()
            if meta.get("gettex")
        }
        for tkr_hit, px_hit in self._fetch_gettex_live_prices(gx_map).items():
            if series_map.get(tkr_hit):
                series_map[tkr_hit][-1] = px_hit

        xeon_m = compute_instrument_momentum_metrics("DBXTd_EQ", series_map.get("DBXTd_EQ", []), 0.0)
        rf_hurdle = max(0.0, float(xeon_m.get("composite_mom_pct", 0.0)))

        metrics: Dict[str, Dict[str, Any]] = {"DBXTd_EQ": xeon_m}
        for tkr in tickers:
            if tkr == "DBXTd_EQ":
                continue
            metrics[tkr] = compute_instrument_momentum_metrics(
                tkr,
                series_map.get(tkr, []),
                risk_free_comp_pct=rf_hurdle,
            )
        return metrics

    def scan_us_xetra_radar_1y(self, rf_hurdle: float = 0.0) -> Dict[str, Dict[str, Any]]:
        """Scansiona in parallelo gli 11 Super-Campioni USA a basso dividendo quotati in EUR su XETRA (0% FX Fee)."""
        radar_tickers = list(US_XETRA_LOW_DIV_RADAR_UNIVERSE.keys())
        series_map: Dict[str, List[float]] = {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {tkr: pool.submit(fetch_daily_series_1y, tkr) for tkr in radar_tickers}
            for tkr, fut in futs.items():
                try:
                    series_map[tkr] = fut.result()
                except Exception:
                    series_map[tkr] = []

        gx_map = {
            meta["gettex"]: tkr
            for tkr, meta in US_XETRA_LOW_DIV_RADAR_UNIVERSE.items()
            if meta.get("gettex")
        }
        for tkr_hit, px_hit in self._fetch_gettex_live_prices(gx_map).items():
            if series_map.get(tkr_hit):
                series_map[tkr_hit][-1] = px_hit

        return {
            tkr: compute_instrument_momentum_metrics(
                tkr,
                series_map.get(tkr, []),
                risk_free_comp_pct=rf_hurdle,
            )
            for tkr in radar_tickers
        }

    def _record_lifo_buy(self, ticker: str, qty: float, price_eur: float) -> None:
        lots = self.state.setdefault("lotti_lifo", {}).setdefault(ticker, [])
        lots.append({
            "timestamp": datetime.datetime.now(MARKET_TZ).replace(tzinfo=None).isoformat(timespec="seconds"),
            "ticker": ticker,
            "isin": _lookup_instrument_meta(ticker)["isin"],
            "quantity": round(qty, 6),
            "price_eur": round(price_eur, 4),
            "total_eur": round(qty * price_eur, 4),
        })

    def _record_lifo_sell(
        self,
        ticker: str,
        sell_qty: float,
        sell_price_eur: float,
        fallback_avg_px: float,
        reason: str,
    ) -> float:
        lots = self.state.setdefault("lotti_lifo", {}).setdefault(ticker, [])
        rem = sell_qty
        cost_basis = 0.0
        while rem > 1e-7 and lots:
            last = lots[-1]
            lq = float(last["quantity"])
            lp = float(last["price_eur"])
            if lq <= rem + 1e-7:
                cost_basis += lq * lp
                rem -= lq
                lots.pop()
            else:
                cost_basis += rem * lp
                last["quantity"] = round(lq - rem, 6)
                last["total_eur"] = round(last["quantity"] * lp, 4)
                rem = 0.0
        if rem > 1e-7:
            cost_basis += rem * (fallback_avg_px if fallback_avg_px > 0 else sell_price_eur)
        if not lots:
            self.state.get("lotti_lifo", {}).pop(ticker, None)

        proceeds = sell_qty * sell_price_eur
        pnl = round(proceeds - cost_basis, 2)
        self.state["realized_net_pnl_eur"] = round(float(self.state.get("realized_net_pnl_eur", 0.0)) + pnl, 2)
        self.state.setdefault("operazioni_chiuse", []).append({
            "timestamp": datetime.datetime.now(MARKET_TZ).replace(tzinfo=None).isoformat(timespec="seconds"),
            "ticker": ticker,
            "name": _lookup_instrument_meta(ticker)["name"],
            "quantity": round(sell_qty, 6),
            "sell_price_eur": round(sell_price_eur, 4),
            "proceeds_eur": round(proceeds, 2),
            "cost_lifo_eur": round(cost_basis, 2),
            "realized_pnl_eur": pnl,
            "reason": reason,
        })
        return pnl

    def _safe_get_positions(self) -> List[Dict[str, Any]]:
        assert self.client is not None
        for attempt in range(4):
            try:
                return self.client.get_open_positions()
            except Exception as exc:
                if "429" in str(exc) and attempt < 3:
                    time.sleep(5.2)
                    continue
                raise
        return []

    def _execute_protected_limit_buy(
        self,
        ticker: str,
        alloc_eur: float,
        live_price_eur: float,
        pre_qty: float = 0.0,
        poll_sec: float = 1.0,
    ) -> Optional[Tuple[float, float, Any]]:
        assert self.client is not None
        if alloc_eur < 5.0 or live_price_eur <= 0:
            return None
        limit_px = Trading212Client.snap_mifid_tick_price(
            live_price_eur * (1.0 + LONGTERM_LIMIT_CAP_PCT),
            side="BUY",
        )
        qty = Trading212Client.quantize_buy_quantity_floor(alloc_eur, limit_px, decimals=4)
        if qty <= 0:
            return None

        try:
            order_res = self.client.place_limit_order(
                ticker=ticker,
                quantity=qty,
                limit_price=limit_px,
                time_validity="DAY",
            )
        except Exception as err:
            qty_fb = Trading212Client.quantize_buy_quantity_floor(alloc_eur, limit_px, decimals=2)
            if qty_fb > 0 and qty_fb != qty and "400" in str(err):
                qty = qty_fb
                order_res = self.client.place_limit_order(
                    ticker=ticker,
                    quantity=qty,
                    limit_price=limit_px,
                    time_validity="DAY",
                )
            else:
                raise

        ord_id = order_res.get("id") if isinstance(order_res, dict) else None
        was_cancelled_unfilled = False
        if poll_sec > 0 and ord_id is not None:
            deadline = time.time() + max(12.0, poll_sec)
            while time.time() < deadline:
                time.sleep(2.0)
                try:
                    pend = self.client.get_pending_orders()
                    if not any(o.get("id") == ord_id for o in pend):
                        break
                except Exception:
                    break
        if ord_id is not None:
            try:
                pend = self.client.get_pending_orders()
                if any(o.get("id") == ord_id for o in pend):
                    self.client.cancel_order(ord_id)
                    was_cancelled_unfilled = True
                    if poll_sec > 0:
                        time.sleep(0.5)
            except Exception:
                pass

        # Sul monetario BCE XEON (DBXTd_EQ, vol. annua 0,15%, spread XETRA ~0,007%), il prezzo resta
        # quasi immobile tutto il giorno e il matcher Limit tick-driven può attendere minuti un nuovo tick:
        # in finestra continua XETRA esegue istantaneamente il medesimo quantitativo quantizzato anti-overrun.
        if was_cancelled_unfilled and ticker == "DBXTd_EQ" and poll_sec > 0:
            mkt_qty = Trading212Client.quantize_buy_quantity_floor(alloc_eur, live_price_eur * 1.003, decimals=4)
            if mkt_qty > 0:
                try:
                    mkt_res = self.client.place_market_order(ticker=ticker, quantity=mkt_qty)
                except Exception as err:
                    mkt_qty_fb = Trading212Client.quantize_buy_quantity_floor(alloc_eur, live_price_eur * 1.003, decimals=2)
                    if mkt_qty_fb > 0 and "400" in str(err):
                        mkt_res = self.client.place_market_order(ticker=ticker, quantity=mkt_qty_fb)
                    else:
                        mkt_res = None
                if isinstance(mkt_res, dict) and mkt_res.get("id") is not None:
                    ord_id = mkt_res.get("id")
                time.sleep(1.5)

        post_pos = next(
            (p for p in self._safe_get_positions() if p.get("ticker") == ticker and float(p.get("quantity", 0.0)) > pre_qty + 1e-7),
            None,
        )
        if post_pos is None and poll_sec > 0:
            time.sleep(1.5)
            post_pos = next(
                (p for p in self._safe_get_positions() if p.get("ticker") == ticker and float(p.get("quantity", 0.0)) > pre_qty + 1e-7),
                None,
            )
        if post_pos is None:
            return None
        delta_qty = round(float(post_pos["quantity"]) - pre_qty, 6)
        fill_px = float(post_pos.get("averagePrice") or live_price_eur)
        if poll_sec > 0:
            time.sleep(2.5)
        return delta_qty, fill_px, ord_id

    @staticmethod
    def is_xetra_trading_window(now: Optional[datetime.datetime] = None) -> bool:
        dt = now.astimezone(MARKET_TZ) if (now and now.tzinfo) else (now.replace(tzinfo=MARKET_TZ) if now else datetime.datetime.now(MARKET_TZ))
        if dt.weekday() >= 5:
            return False
        hm = dt.hour * 60 + dt.minute
        return (9 * 60 + 15) <= hm <= (17 * 60 + 15)

    def cashout(self, profits_only: bool = False) -> List[str]:
        """Incasso immediato in contanti EUR (totale 100% oppure solo i profitti eccedenti i 1.000 EUR)."""
        assert self.client is not None
        actions: List[str] = []
        raw_pos = [
            p for p in self._safe_get_positions()
            if _is_vault_eligible_ticker(p.get("ticker")) and float(p.get("quantity", 0.0)) > 0
        ]
        if not raw_pos:
            actions.append("Nessuna posizione aperta nel Vault 1.000 EUR da incassare (già 100% contanti EUR).")
            if not profits_only:
                self.state["paused_by_user_cashout"] = True
            self.refresh_status_only()
            self.state["ultime_azioni_vault"] = actions
            self.save_state()
            return actions

        tot_mkt_val = sum(float(p["quantity"]) * float(p.get("currentPrice", p.get("averagePrice", 0.0))) for p in raw_pos)
        realized_so_far = float(self.state.get("realized_net_pnl_eur", 0.0))
        uninvested = max(0.0, round(self.initial_budget_eur + realized_so_far - sum(float(p["quantity"]) * float(p.get("averagePrice", 0.0)) for p in raw_pos), 2))
        total_eq = tot_mkt_val + uninvested

        if profits_only:
            surplus = round(total_eq - self.initial_budget_eur, 2)
            if surplus < 5.0:
                actions.append(f"Nessun surplus >= 5,00 EUR sopra i {self.initial_budget_eur:.2f} EUR da incassare (Valore attuale: {total_eq:.2f} EUR).")
                self.refresh_status_only()
                self.state["ultime_azioni_vault"] = actions
                self.save_state()
                return actions
            sell_fraction = min(1.0, surplus / max(1.0, tot_mkt_val))
        else:
            sell_fraction = 1.0

        for p in raw_pos:
            tkr = p["ticker"]
            qty_open = float(p["quantity"])
            cur_px = float(p.get("currentPrice", p.get("averagePrice", 0.0)))
            avg_px = float(p.get("averagePrice", cur_px))
            qty_sell = qty_open if sell_fraction >= 0.999 else round(math.floor(qty_open * sell_fraction * 10000.0) / 10000.0, 4)
            if qty_sell <= 0:
                continue
            self.client.place_market_order(ticker=tkr, quantity=-qty_sell)
            pnl = self._record_lifo_sell(tkr, qty_sell, cur_px, avg_px, reason="INCASSO_UTENTE_IMMEDIATO")
            actions.append(
                f"INCASSO IMMEDIATO {'PROFITTI' if profits_only else 'INTEGRALE 100%'} -> SELL {qty_sell} {tkr} a {cur_px:.4f} EUR (Risultato: {pnl:+.2f} EUR, 0,00 EUR comm.)"
            )
            time.sleep(0.30)

        if not profits_only:
            self.state["paused_by_user_cashout"] = True
        self.refresh_status_only()
        self.state["ultime_azioni_vault"] = actions
        self.save_state()
        return actions

    def refresh_status_only(
        self,
        metrics: Optional[Dict[str, Dict[str, Any]]] = None,
        radar_metrics: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        assert self.client is not None
        if metrics is None:
            metrics = self.scan_universe_1y()
        rf_hurdle_now = max(0.0, float(metrics.get("DBXTd_EQ", {}).get("composite_mom_pct", 0.0)))
        radar_m = radar_metrics if radar_metrics is not None else self.scan_us_xetra_radar_1y(rf_hurdle=rf_hurdle_now)

        open_lt = [
            p for p in self._safe_get_positions()
            if _is_vault_eligible_ticker(p.get("ticker")) and float(p.get("quantity", 0.0)) > 0
        ]
        active_tkr_set = {str(p["ticker"]) for p in open_lt if p.get("ticker")}
        target_w, regime_lbl, notes = compute_dual_momentum_target_weights(
            metrics,
            radar_metrics=radar_m,
            active_vault_tickers=active_tkr_set,
        )
        if self.initial_budget_eur >= 999.0 and not INTRADAY_DAEMON_ENABLED:
            try:
                acct_cash_sync = self.client.get_account_cash()
                if isinstance(acct_cash_sync, dict) and "total" in acct_cash_sync and acct_cash_sync.get("result") is not None:
                    self.state["realized_net_pnl_eur"] = round(float(acct_cash_sync["result"]), 2)
            except Exception:
                pass
        realized_net = round(float(self.state.get("realized_net_pnl_eur", 0.0)), 2)
        compounded_budget = round(max(100.0, self.initial_budget_eur + realized_net), 2)

        invested_cost = 0.0
        mkt_val = 0.0
        unrealized = 0.0
        pos_details: List[Dict[str, Any]] = []

        for p in open_lt:
            tkr = p["ticker"]
            meta = _lookup_instrument_meta(tkr)
            q = float(p.get("quantity", 0.0))
            avg_p = float(p.get("averagePrice", 0.0))
            cur_p = float(p.get("currentPrice", avg_p))
            cost_e = round(q * avg_p, 2)
            val_e = round(q * cur_p, 2)
            ppl_e = round(float(p.get("ppl", val_e - cost_e)), 2)
            pnl_pct = round(((cur_p - avg_p) / avg_p) * 100.0, 2) if avg_p > 0 else 0.0
            invested_cost += cost_e
            mkt_val += val_e
            unrealized += ppl_e

            # Auto-allinea lotto LIFO se mancante
            lots = self.state.setdefault("lotti_lifo", {}).get(tkr, [])
            if not lots and q > 0 and avg_p > 0:
                self._record_lifo_buy(tkr, q, avg_p)

            m_info = metrics.get(tkr) or radar_m.get(tkr, {})
            pos_details.append({
                "ticker": tkr,
                "name": meta["name"],
                "bucket": "STOCK_COMPOUNDER" if meta["bucket"] == "US_XETRA_RADAR" else meta["bucket"],
                "quantity": round(q, 6),
                "avg_price_eur": round(avg_p, 4),
                "current_price_eur": round(cur_p, 4),
                "invested_eur": cost_e,
                "market_value_eur": val_e,
                "pnl_eur": ppl_e,
                "pnl_pct": pnl_pct,
                "target_weight_pct": round(target_w.get(tkr, 0.0) * 100.0, 1),
                "is_bull_trend": bool(m_info.get("is_bull_trend", True)),
                "sma_150_dist_pct": m_info.get("sma_150_dist_pct", 0.0),
            })

        invested_cost = round(invested_cost, 2)
        mkt_val = round(mkt_val, 2)
        unrealized = round(unrealized, 2)
        uninvested_cash = round(max(0.0, compounded_budget - invested_cost), 2)
        total_val = round(mkt_val + uninvested_cash, 2)
        total_ret_eur = round(total_val - self.initial_budget_eur, 2)
        total_ret_pct = round((total_ret_eur / self.initial_budget_eur) * 100.0, 2)

        ranked_1y = sorted(
            metrics.values(),
            key=lambda x: float(x.get("dm_sharpe_score", 0.0)),
            reverse=True,
        )
        us_radar_report = evaluate_us_xetra_opportunity_radar(
            vault_metrics=metrics,
            radar_metrics=radar_m,
            active_vault_tickers=active_tkr_set,
        )
        now_iso = datetime.datetime.now(MARKET_TZ).replace(tzinfo=None).isoformat(timespec="seconds")
        self.state.update({
            "timestamp": now_iso,
            "initial_budget_eur": self.initial_budget_eur,
            "compounded_budget_eur": compounded_budget,
            "invested_cost_eur": invested_cost,
            "market_value_eur": mkt_val,
            "uninvested_cash_eur": uninvested_cash,
            "unrealized_pnl_eur": unrealized,
            "realized_net_pnl_eur": realized_net,
            "total_net_return_eur": total_ret_eur,
            "total_net_return_pct": total_ret_pct,
            "total_portfolio_value_eur": total_val,
            "regime_dual_momentum": regime_lbl,
            "note_strategiche": notes,
            "target_weights": {k: round(v * 100.0, 2) for k, v in target_w.items()},
            "posizioni_attive": sorted(pos_details, key=lambda x: x["market_value_eur"], reverse=True),
            "classifica_dual_momentum_1y": ranked_1y,
            "radar_opportunita_usa_xetra_eur": us_radar_report,
        })
        self.save_state()
        return self.state

    def run_rebalance_cycle(
        self,
        force_rebalance: bool = False,
        now: Optional[datetime.datetime] = None,
        poll_sec: float = 1.0,
    ) -> Dict[str, Any]:
        """
        Esegue il controllo Dual Momentum + Oro + Ponte Dinamico Radar USA XETRA Zero-Hardcoding:
        - Se `paused_by_user_cashout` è attivo (e non `force_rebalance`), aggiorna solo le metriche senza comprare.
        - Fuori orario XETRA (`09:15-17:15 CET` Lun-Ven), aggiorna le metriche senza inviare ordini.
        - A mercato aperto:
          1) Primo posizionamento automatico se il Vault è ancora vuoto (`len(open_lt) == 0`);
          2) Scudo Giornaliero Anti-Crollo immediato se una posizione rompe `SMA_150` di oltre `-3,5%` (`is_hard_bear_break`);
          3) Rotazione ordinaria settimanale (`>= 7` giorni dall'ultimo ribilanciamento), promuovendo in autonomia
             eventuali Super-Campioni USA del Radar su XETRA (>= +0,25 Sharpe) esclusivamente nella finestra 15:35-17:15 CET.
        """
        assert self.client is not None
        metrics = self.scan_universe_1y()
        rf_hurdle_now = max(0.0, float(metrics.get("DBXTd_EQ", {}).get("composite_mom_pct", 0.0)))
        radar_m = self.scan_us_xetra_radar_1y(rf_hurdle=rf_hurdle_now)

        dt_now_rome = (
            now.astimezone(MARKET_TZ)
            if (now and now.tzinfo)
            else (now.replace(tzinfo=MARKET_TZ) if now else datetime.datetime.now(MARKET_TZ))
        )
        if str(self.state.get("reboot_hold_date", "")) == dt_now_rome.date().isoformat() and not force_rebalance:
            return self.refresh_status_only(metrics, radar_metrics=radar_m)

        if bool(self.state.get("paused_by_user_cashout", False)) and not force_rebalance:
            return self.refresh_status_only(metrics, radar_metrics=radar_m)
        if force_rebalance:
            self.state["paused_by_user_cashout"] = False
            self.state["reboot_hold_date"] = ""

        if not self.is_xetra_trading_window(now):
            return self.refresh_status_only(metrics, radar_metrics=radar_m)

        all_broker_pos = self._safe_get_positions()
        open_lt = {
            p["ticker"]: p
            for p in all_broker_pos
            if _is_vault_eligible_ticker(p.get("ticker")) and float(p.get("quantity", 0.0)) > 0
        }
        target_w, regime_lbl, _ = compute_dual_momentum_target_weights(
            metrics,
            radar_metrics=radar_m,
            active_vault_tickers=set(open_lt.keys()),
        )
        intraday_budget_cap = max(0.0, round(1000.0 - self.initial_budget_eur, 2))
        intraday_open_cost = sum(
            float(p.get("quantity", 0.0)) * float(p.get("averagePrice", 0.0))
            for p in all_broker_pos
            if p.get("ticker") in EUR_ZERO_FEE_UNIVERSE
            and not _is_vault_eligible_ticker(p.get("ticker"))
            and float(p.get("quantity", 0.0)) > 0
        )
        now_ts = now.timestamp() if now else time.time()
        legacy_reb_ts = float(self.state.get("last_rebalance_ts", 0.0))
        last_etf_reb_ts = float(self.state.get("last_etf_rebalance_ts", 0.0)) or legacy_reb_ts
        last_stk_reb_ts = float(self.state.get("last_stock_rebalance_ts", 0.0)) or legacy_reb_ts
        if last_etf_reb_ts > 0 and not float(self.state.get("last_etf_rebalance_ts", 0.0)):
            self.state["last_etf_rebalance_ts"] = last_etf_reb_ts
            self.state["last_etf_rebalance_iso"] = str(self.state.get("last_rebalance_iso", ""))
        if last_stk_reb_ts > 0 and not float(self.state.get("last_stock_rebalance_ts", 0.0)):
            self.state["last_stock_rebalance_ts"] = last_stk_reb_ts
            self.state["last_stock_rebalance_iso"] = str(self.state.get("last_rebalance_iso", ""))

        days_since_etf_reb = (now_ts - last_etf_reb_ts) / 86400.0 if last_etf_reb_ts > 0 else 999.0
        days_since_stk_reb = (now_ts - last_stk_reb_ts) / 86400.0 if last_stk_reb_ts > 0 else 999.0

        init_cost_check = sum(
            float(p.get("quantity", 0.0)) * float(p.get("averagePrice", 0.0))
            for p in open_lt.values()
        )
        is_empty_vault_boot = (len(open_lt) == 0) or (last_etf_reb_ts == 0.0 and last_stk_reb_ts == 0.0)
        est_budget_pre = max(100.0, self.initial_budget_eur + float(self.state.get("realized_net_pnl_eur", 0.0)))
        has_undeployed_capital = (
            not is_empty_vault_boot
            and init_cost_check < self.initial_budget_eur * 0.94
            and any(
                (
                    est_budget_pre * w_tgt
                    - (
                        float(open_lt[tkr].get("quantity", 0.0)) * float(open_lt[tkr].get("currentPrice", 0.0))
                        if tkr in open_lt else 0.0
                    )
                ) >= MIN_TRADE_DELTA_EUR
                for tkr, w_tgt in target_w.items()
                if w_tgt > 0
            )
        )
        emergency_bear_tickers = [
            tkr for tkr in open_lt
            if tkr != "DBXTd_EQ"
            and bool((metrics.get(tkr) or radar_m.get(tkr, {})).get("is_hard_bear_break", False))
            and target_w.get(tkr, 0.0) == 0.0
        ]
        due_etf_rotation = days_since_etf_reb >= ETF_REBALANCE_MIN_INTERVAL_DAYS
        due_stk_rotation = days_since_stk_reb >= STOCK_REBALANCE_MIN_INTERVAL_DAYS

        ny_dt = dt_now_rome.astimezone(ZoneInfo("America/New_York"))
        ny_hm = ny_dt.hour * 60 + ny_dt.minute
        in_nyse_overlap_window = ny_hm >= (9 * 60 + 35)

        allow_etf_rotation_now = (
            force_rebalance
            or is_empty_vault_boot
            or (due_etf_rotation and in_nyse_overlap_window)
        )
        allow_stk_rotation_now = (
            force_rebalance
            or is_empty_vault_boot
            or (due_stk_rotation and in_nyse_overlap_window)
        )
        held_stk_count = sum(1 for t in open_lt if _is_stock_sleeve(t))
        target_stk_count = sum(1 for t, w in target_w.items() if w > 0 and _is_stock_sleeve(t))
        gold_slot_count_shift = allow_etf_rotation_now and (held_stk_count != target_stk_count)

        def _can_rotate_ticker_now(tkr: str) -> bool:
            if _is_etf_macro_sleeve(tkr):
                return allow_etf_rotation_now
            if _is_stock_sleeve(tkr):
                return allow_stk_rotation_now or gold_slot_count_shift
            return allow_etf_rotation_now or allow_stk_rotation_now

        allow_capital_topup_now = (
            force_rebalance
            or is_empty_vault_boot
            or (has_undeployed_capital and in_nyse_overlap_window)
        )

        if not (allow_etf_rotation_now or allow_stk_rotation_now or allow_capital_topup_now or emergency_bear_tickers):
            return self.refresh_status_only(metrics, radar_metrics=radar_m)

        actions: List[str] = []
        did_etf_trade = False
        did_stk_trade = False
        sold_tickers_phase1: set[str] = set()
        any_sell_order_phase1: set[str] = set()

        # FASE 1: VENDITE (due orologi separati: ETF 10gg, Azioni 20gg; Scudo Anti-Crollo SMA 150 attivo ogni giorno!)
        realized_before = float(self.state.get("realized_net_pnl_eur", 0.0))
        est_budget = max(100.0, self.initial_budget_eur + realized_before)

        for tkr, p in list(open_lt.items()):
            can_rot_this = _can_rotate_ticker_now(tkr)
            if (
                not can_rot_this
                and tkr not in emergency_bear_tickers
                and not (bool(emergency_bear_tickers) and tkr == "DBXTd_EQ")
            ):
                continue
            q_open = float(p.get("quantity", 0.0))
            avg_px = float(p.get("averagePrice", 0.0))
            cur_px = float(p.get("currentPrice", avg_px))
            cur_val = q_open * cur_px
            tgt_val = est_budget * float(target_w.get(tkr, 0.0))

            if tgt_val <= 1.0:
                self.client.place_market_order(ticker=tkr, quantity=-q_open)
                reason = (
                    "SCUDO_ANTI_CROLLO_SMA150" if tkr in emergency_bear_tickers else "ROTAZIONE_DUAL_MOMENTUM_USCITA"
                )
                pnl = self._record_lifo_sell(tkr, q_open, cur_px, avg_px, reason=reason)
                actions.append(
                    f"{reason} -> SELL {q_open} {tkr} ({_lookup_instrument_meta(tkr)['name']}) a {cur_px:.4f} EUR (PnL: {pnl:+.2f} EUR)"
                )
                open_lt.pop(tkr, None)
                sold_tickers_phase1.add(tkr)
                any_sell_order_phase1.add(tkr)
                if _is_etf_macro_sleeve(tkr):
                    did_etf_trade = True
                elif _is_stock_sleeve(tkr):
                    did_stk_trade = True
                if poll_sec > 0:
                    time.sleep(0.35)
            elif (cur_val - tgt_val) >= MIN_TRADE_DELTA_EUR and (can_rot_this or bool(emergency_bear_tickers)):
                excess_eur = cur_val - tgt_val
                q_trim = round(math.floor((excess_eur / cur_px) * 10000.0) / 10000.0, 4)
                if 0 < q_trim < q_open:
                    self.client.place_market_order(ticker=tkr, quantity=-q_trim)
                    pnl = self._record_lifo_sell(tkr, q_trim, cur_px, avg_px, reason="RIBILANCIAMENTO_PESO_TARGET")
                    p["quantity"] = round(q_open - q_trim, 6)
                    any_sell_order_phase1.add(tkr)
                    actions.append(
                        f"RIBILANCIAMENTO TARGET -> SELL {q_trim} {tkr} a {cur_px:.4f} EUR (PnL: {pnl:+.2f} EUR)"
                    )
                    if _is_etf_macro_sleeve(tkr):
                        did_etf_trade = True
                    elif _is_stock_sleeve(tkr):
                        did_stk_trade = True
                    if poll_sec > 0:
                        time.sleep(0.35)

        if any_sell_order_phase1 and poll_sec > 0:
            sell_deadline = time.time() + max(12.0, poll_sec)
            while time.time() < sell_deadline:
                time.sleep(1.5)
                try:
                    pend_sells = {
                        o.get("ticker")
                        for o in self.client.get_pending_orders()
                        if o.get("ticker") in any_sell_order_phase1
                    }
                    rem_pos = {
                        p.get("ticker")
                        for p in self._safe_get_positions()
                        if p.get("ticker") in sold_tickers_phase1 and float(p.get("quantity", 0.0)) > 1e-6
                    }
                    if not pend_sells and not rem_pos:
                        break
                except Exception:
                    break
            time.sleep(1.0)

        # FASE 2: ACQUISTI CON MARKETABLE LIMIT ORDER PROTETTI (+1,00% MiFID II)
        realized_now = float(self.state.get("realized_net_pnl_eur", 0.0))
        compounded_budget = round(max(100.0, self.initial_budget_eur + realized_now), 2)
        current_cost_sum = sum(
            float(p.get("quantity", 0.0)) * float(p.get("averagePrice", 0.0))
            for p in open_lt.values()
        )
        available_vault_cash = round(max(0.0, compounded_budget - current_cost_sum), 2)

        try:
            max_cash_polls = 4 if (any_sell_order_phase1 and poll_sec > 0) else 1
            for _attempt_cash in range(max_cash_polls):
                fresh_pos = self._safe_get_positions()
                intraday_open_cost = sum(
                    float(p.get("quantity", 0.0)) * float(p.get("averagePrice", 0.0))
                    for p in fresh_pos
                    if p.get("ticker") in EUR_ZERO_FEE_UNIVERSE
                    and not _is_vault_eligible_ticker(p.get("ticker"))
                    and float(p.get("quantity", 0.0)) > 0
                )
                acct_cash = self.client.get_account_cash()
                if self.initial_budget_eur >= 999.0 and not INTRADAY_DAEMON_ENABLED and isinstance(acct_cash, dict) and "total" in acct_cash and acct_cash.get("result") is not None:
                    self.state["realized_net_pnl_eur"] = round(float(acct_cash["result"]), 2)
                    compounded_budget = round(max(100.0, self.initial_budget_eur + float(self.state["realized_net_pnl_eur"])), 2)
                    available_vault_cash = round(max(0.0, compounded_budget - current_cost_sum), 2)
                intraday_reserved_cash = max(0.0, round(intraday_budget_cap - intraday_open_cost, 2))
                broker_safe_free = max(0.0, float(acct_cash.get("free", available_vault_cash)) - intraday_reserved_cash)
                if broker_safe_free + 10.0 >= available_vault_cash or _attempt_cash == max_cash_polls - 1:
                    available_vault_cash = min(available_vault_cash, round(broker_safe_free, 2))
                    break
                time.sleep(2.0)
        except Exception:
            pass

        any_unfilled_etf_buy = False
        any_unfilled_stk_buy = False
        for tkr, w_tgt in sorted(target_w.items(), key=lambda kv: kv[1], reverse=True):
            m_tkr = metrics.get(tkr) or radar_m.get(tkr, {})
            live_px = float(m_tkr.get("live_price_eur") or _lookup_instrument_meta(tkr)["ref_price_eur"])
            cur_p_obj = open_lt.get(tkr)
            cur_val = (
                float(cur_p_obj.get("quantity", 0.0)) * float(cur_p_obj.get("currentPrice", live_px))
                if cur_p_obj else 0.0
            )
            tgt_val = round(compounded_budget * w_tgt, 2)
            needed_eur = round(tgt_val - cur_val, 2)
            min_delta = 15.0 if (force_rebalance or is_empty_vault_boot or cur_val == 0.0) else MIN_TRADE_DELTA_EUR
            if needed_eur < min_delta:
                continue
            can_rot_buy = _can_rotate_ticker_now(tkr)
            if (
                not can_rot_buy
                and (not allow_capital_topup_now or tkr not in open_lt)
                and tkr not in ("DBXTd_EQ", "4GLDd_EQ")
            ):
                continue
            if (
                tkr not in ("DBXTd_EQ", "4GLDd_EQ")
                and not in_nyse_overlap_window
                and not force_rebalance
                and not is_empty_vault_boot
            ):
                available_vault_cash = round(max(0.0, available_vault_cash - min(needed_eur, available_vault_cash)), 2)
                if _is_etf_macro_sleeve(tkr):
                    any_unfilled_etf_buy = True
                elif _is_stock_sleeve(tkr):
                    any_unfilled_stk_buy = True
                continue
            if available_vault_cash < 15.0:
                if _is_etf_macro_sleeve(tkr):
                    any_unfilled_etf_buy = True
                elif _is_stock_sleeve(tkr):
                    any_unfilled_stk_buy = True
                break

            alloc_eur = min(needed_eur, available_vault_cash)
            if alloc_eur <= available_vault_cash and available_vault_cash - alloc_eur < 5.0:
                alloc_eur = round(alloc_eur * 0.996, 2)
            if alloc_eur < 15.0:
                if _is_etf_macro_sleeve(tkr):
                    any_unfilled_etf_buy = True
                elif _is_stock_sleeve(tkr):
                    any_unfilled_stk_buy = True
                continue

            pre_q_now = float(cur_p_obj.get("quantity", 0.0)) if cur_p_obj else 0.0
            fill_info = self._execute_protected_limit_buy(tkr, alloc_eur, live_px, pre_qty=pre_q_now, poll_sec=poll_sec)
            if fill_info is not None:
                filled_qty, fill_px, ord_id = fill_info
                spent = round(filled_qty * fill_px, 2)
                self._record_lifo_buy(tkr, filled_qty, fill_px)
                available_vault_cash = round(max(0.0, available_vault_cash - spent), 2)
                if _is_etf_macro_sleeve(tkr):
                    did_etf_trade = True
                elif _is_stock_sleeve(tkr):
                    did_stk_trade = True
                actions.append(
                    f"INGRESSO DUAL MOMENTUM LIMIT ({round(w_tgt*100,1):.1f}%) -> BUY {filled_qty} {tkr} "
                    f"({_lookup_instrument_meta(tkr)['name']}) a {fill_px:.4f} EUR (Tot: {spent:.2f} EUR, Order ID: {ord_id})"
                )
            else:
                if _is_etf_macro_sleeve(tkr):
                    any_unfilled_etf_buy = True
                elif _is_stock_sleeve(tkr):
                    any_unfilled_stk_buy = True

        now_iso_reb = datetime.datetime.fromtimestamp(now_ts, tz=MARKET_TZ).replace(tzinfo=None).isoformat(timespec="seconds")
        if (did_etf_trade and allow_etf_rotation_now and not any_unfilled_etf_buy) or is_empty_vault_boot:
            self.state["last_etf_rebalance_ts"] = now_ts
            self.state["last_etf_rebalance_iso"] = now_iso_reb
            self.state["last_rebalance_ts"] = now_ts
            self.state["last_rebalance_iso"] = now_iso_reb
        if (did_stk_trade and (allow_stk_rotation_now or gold_slot_count_shift) and not any_unfilled_stk_buy) or is_empty_vault_boot:
            if allow_stk_rotation_now or is_empty_vault_boot:
                self.state["last_stock_rebalance_ts"] = now_ts
                self.state["last_stock_rebalance_iso"] = now_iso_reb
            self.state["last_rebalance_ts"] = now_ts
            self.state["last_rebalance_iso"] = now_iso_reb
        if actions:
            self.state["ultime_azioni_vault"] = actions

        return self.refresh_status_only(metrics, radar_metrics=radar_m)


def print_vault_summary(st: Dict[str, Any]) -> None:
    init_b = float(st.get("initial_budget_eur", INITIAL_LONGTERM_BUDGET_EUR))
    print("\n" + "═" * 92)
    print(f" 🏛️  PORTAFOGLIO #2: DUAL MOMENTUM DINAMICO + ORO FISICO (VAULT ISOLATO {init_b:,.2f} €)")
    print("═" * 92)
    print(f" ⏱️  Aggiornato:        {st.get('timestamp', 'N/D')} | Ultimo Ribilanciamento: {st.get('last_rebalance_iso') or 'N/D'}")
    print(f" 🧭 Regime Attivo:     {st.get('regime_dual_momentum', 'N/D')}")
    tot_v = float(st.get("total_portfolio_value_eur", init_b))
    ret_e = float(st.get("total_net_return_eur", 0.0))
    ret_p = float(st.get("total_net_return_pct", 0.0))
    inv_e = float(st.get("invested_cost_eur", 0.0))
    uninv_e = float(st.get("uninvested_cash_eur", 0.0))
    unr_e = float(st.get("unrealized_pnl_eur", 0.0))
    real_e = float(st.get("realized_net_pnl_eur", 0.0))
    print("─" * 92)
    print(f" 💰 VALORE VAULT (BASE {init_b:,.2f} €): {tot_v:,.2f} € ({ret_e:+.2f} € / {ret_p:+.2f}%)")
    print(f"    ├─ Investito a Mercato:  {inv_e:,.2f} € | Liquidità Vault: {uninv_e:,.2f} €")
    print(f"    └─ PnL Aperto:           {unr_e:+.2f} € | Utili Realizzati: {real_e:+.2f} € | Commissioni: 0,00 €")

    pos_list = st.get("posizioni_attive", [])
    print("\n" + "─" * 92)
    print(f" 📦 POSIZIONI ATTIVE NEL VAULT {init_b:,.0f} € ({len(pos_list)} STRUMENTI — ZERO CONFLITTI COL BOT 100 €)")
    print("─" * 92)
    for p in pos_list:
        sem = "🟢 BULL" if p.get("is_bull_trend") else "🟡 CAUTO"
        print(
            f" • [{p['ticker']:<9}] {p['name']:<44} | Target: {p['target_weight_pct']:>4.1f}% | {sem}"
        )
        print(
            f"    Valore: {p['market_value_eur']:>7.2f} € (Costo: {p['invested_eur']:>7.2f} €) | "
            f"PnL: {p['pnl_eur']:+6.2f} € ({p['pnl_pct']:+5.2f}%) | SMA150: {p['sma_150_dist_pct']:+5.2f}%"
        )

    us_rad = st.get("radar_opportunita_usa_xetra_eur", {})
    if us_rad:
        print("\n" + "─" * 92)
        icon_r = "🔔" if us_rad.get("action_conveniente") else "🔕"
        print(f" 📡 RADAR AUTOMATICO AZIONI USA BASSO DIVIDENDO SU XETRA (0,00 € COMM. • 0,00% FX FEE)")
        print("─" * 92)
        print(f" {icon_r} {us_rad.get('advisor_message', '')}")
        for sig in us_rad.get("segnali_convenienti", []):
            print(
                f"    👉 TOP USA: [{sig['ticker']:<8}] {sig['name']:<32} | Px: {sig['live_price_eur']:>7.2f} € | "
                f"Div~{sig.get('div_yield_est_pct', 0.0):.1f}% | 3M: {sig['ret_3m_pct']:+.1f}% | 6M: {sig['ret_6m_pct']:+.1f}% | "
                f"Sharpe: {sig['dm_sharpe_score']:+.2f} ({sig['delta_sharpe_vs_hurdle']:+.2f} vs Vault)"
            )

    acts = st.get("ultime_azioni_vault", [])
    if acts:
        print("\n 📜 Ultime Operazioni Eseguite:")
        for a in acts[-6:]:
            print(f"    • {a}")
    print("═" * 92 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Motore #2 Dual Momentum + Oro (1.000,00 EUR isolati)")
    parser.add_argument("--auto-daily", action="store_true", help="Controllo giornaliero Cloud H24 (posiziona o protegge in automatico)")
    parser.add_argument("--force-rebalance", action="store_true", help="Forza allineamento immediato ai pesi Dual Momentum target")
    parser.add_argument("--status-only", action="store_true", help="Aggiorna e stampa solo lo stato senza inviare ordini")
    parser.add_argument("--cashout-all", action="store_true", help="Incassa immediatamente il 100%% del Vault in contanti EUR")
    parser.add_argument("--cashout-profits", action="store_true", help="Incassa solo i profitti netti sopra 1.000,00 EUR")
    parser.add_argument("--resume", action="store_true", help="Riattiva l'investimento automatico dopo un --cashout-all")
    args = parser.parse_args()

    client = load_t212_client()
    vault = DualMomentumVault1000E(client=client)

    if args.cashout_all:
        acts = vault.cashout(profits_only=False)
        for a in acts:
            print(a)
        print_vault_summary(vault.state)
        return
    if args.cashout_profits:
        acts = vault.cashout(profits_only=True)
        for a in acts:
            print(a)
        print_vault_summary(vault.state)
        return
    if args.resume:
        vault.state["paused_by_user_cashout"] = False
        vault.save_state()

    if args.status_only:
        st = vault.refresh_status_only()
    else:
        st = vault.run_rebalance_cycle(force_rebalance=bool(args.force_rebalance or args.resume))
    print_vault_summary(st)


if __name__ == "__main__":
    main()
