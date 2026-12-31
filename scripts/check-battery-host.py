#!/usr/bin/env python3
"""Host tests of the battery manager codec, refresh cycle, AC sync/debounce, health metadata and charge limit."""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'kits/sheng' if (ROOT / 'kits/sheng').is_dir() else ROOT / 'package'

REQUIRED_BATTERY_TOKENS = (
    'kIOPMSetACAdaptorConnected',
    'kIOPMSetValue',
    'sheng_battmgr_root_ac_sync',
    'sheng_battmgr_ac_debounce',
    'sheng_battmgr_should_request_user_active',
    'SHENG_PM_BIT_WAKE_ON_AC',
    'SHENG_PM_BIT_AC_CONNECTED',
    'sheng_power_policy_set_ac',
    'sheng_battery_ac_connected',
    'sheng_power_read_charge_limit',
    'bm.suspend_in_flight >= 0',
    'setAtWarnLevel(',
    'setAdapterInfo(',
    'setSerial(',
    'kIOPMPSBatteryHealthKey',
    '"PermanentFailureStatus"',
    '"MaximumCapacityPercent"',
    '"BatteryData"',
    '"ChargerData"',
    '"NotChargingReason"',
    '"SlowChargingReason"',
    '0x400000u',
    'setExternalChargeCapable(s.external && !s.charge_inhibited)',
    'BmSmartChg',
    'bm.smart_chg_mode',
)

battery_src = (PACKAGE / 'ShengBattery.cpp').read_text()
missing = [tok for tok in REQUIRED_BATTERY_TOKENS if tok not in battery_src]
if missing:
    raise SystemExit(f'FAIL battery contract: missing {missing} in ShengBattery.cpp')

sleep_handler = battery_src[battery_src.index('static IOReturn sleepWake'):
                            battery_src.index('void ensureSleepInterest')]
if 'kIOMessageSystemHasPoweredOn || message == kIOMessageSystemWillNotSleep' not in sleep_handler:
    raise SystemExit('FAIL sleeping charge contract: kIOMessageSystemWillNotSleep must cancel pending sleep state')

sleep_branch = battery_src[battery_src.index('if (__atomic_exchange_n(&self->sleepPending'):
                           battery_src.index('if (__atomic_exchange_n(&self->wakePending',
                                             battery_src.index('if (__atomic_exchange_n(&self->sleepPending'))]
timer_stop = sleep_branch.index('self->updateChargeThermalTimer(false);')
forced_step = sleep_branch.index('self->stepChargeThermal(true, true);')
pumped = sleep_branch.index('self->pump();', forced_step)
if not (timer_stop < forced_step < pumped):
    raise SystemExit('FAIL sleeping charge contract: WillSleep must force CHG_ONLY after stopping timer and pump commands')
if 'void stepChargeThermal(bool externalConnected, bool forcePanelOff = false)' not in battery_src:
    raise SystemExit('FAIL sleeping charge contract: charge-thermal step must accept a forced panel-off request')
if 'const bool panelOff = forcePanelOff ||' not in battery_src:
    raise SystemExit('FAIL sleeping charge contract: forced panel-off must select CHG_ONLY')

battmgr_src = (PACKAGE / 'ShengBattmgr.c').read_text()
if 'put32(out + 16, SHENG_BATTMGR_INPUT_SUSPEND)' in battmgr_src or 'prop == SHENG_BATTMGR_INPUT_SUSPEND' in battmgr_src:
    raise SystemExit('FAIL battmgr contract: 0x2a (SHENG_BATTMGR_INPUT_SUSPEND) must be read-only, never written')
if 'put32(out + 16, SHENG_BATTMGR_SMART_CHG)' not in battmgr_src:
    raise SystemExit('FAIL battmgr contract: missing OP_BOARD_SET write to SHENG_BATTMGR_SMART_CHG (0x70)')

with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / 'battmgr-host'
    subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-O1', '-g', '-fsanitize=address,undefined',
                    str(PACKAGE / 'tests/battmgr_host.c'), str(PACKAGE / 'ShengBattmgr.c'), '-o', str(exe)], check=True)
    out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.strip()
print(f'{out} (+ {len(REQUIRED_BATTERY_TOKENS)} ShengBattery.cpp token checks and 4 sleep charge checks)')
sys.exit(0 if out.startswith('PASS') else 1)
