#!/usr/bin/env python3
"""Apply the sheng no-passcode keybag / LocalAuthentication + Touch ID fixes.

The seeded macOS account has a software AKS keybag (`aks-keybag=1`) without a
stored keybag passcode.  AppleKeyStoreState then advertised the keybag as
"no passcode" (NO_PIN + lock_state 3).  LocalAuthentication interpreted that
as PasscodeNotSet and rejected every password typed in its sheets (e.g. the
Gatekeeper "Open Anyway" prompt), while the NativeTouchID daemon reported the
SKS lock state as unavailable and never started a fingerprint match.

This patch keeps the keybag engine itself untouched (key wrapping and Data
compatibility stay identical), but:

  * advertises the passwordless software keybag as the unlocked macOS state
    (selector 7 = unlocked-since-boot, sls = unlocked) instead of NO_PIN /
    disabled, so LocalAuthentication falls back to PAM/OpenDirectory for the
    login password and keeps Touch ID available;
  * makes the no-passcode BioUnlock branch issue the same 30 s sls=7 token
    as the passcode branch (visible to LocalAuthentication's lastatus helper);
  * lets sheng-biometricd report SKS unlock/Apple Pay availability without
    requiring a keybag passcode.
"""
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
AKS = ROOT / "UniXNU/drivers/AppleKeyStoreState"
DAEMON = ROOT / "device/drivers/NativeTouchID"


def patch(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        raise SystemExit(f"{path}: expected 1 occurrence, found {count}:\n{old[:200]}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"patched {path}")


# 1. Report the passcode-less software keybag as unlocked/first-unlock-done.
kb = AKS / "NativeKeyStoreKeybag.h"
patch(
    kb,
    """    uint32_t stateFlags() const {
        uint32_t f = 0u;
        if (locked_ || corrupted_) f |= kStateLocked;
        if (!hasPasscode_) f |= kStateNoPasscode;
        if (unlockedSinceBoot_) f |= kStateUnlockedSinceBoot;
        return f;
    }

    uint32_t stateFlagsFor(uint32_t uid) const {
        if (corrupted_) return kStateLocked | (!hasPasscode_ ? kStateNoPasscode : 0u);
        if (!hasPasscode_) return kStateNoPasscode | kStateUnlockedSinceBoot;
""",
    """    uint32_t stateFlags() const {
        uint32_t f = 0u;
        /* Seeded macOS accounts have no keybag passcode.  Keep advertising the
         * unlocked-since-boot state without NO_PIN so LocalAuthentication does
         * not short-circuit with PasscodeNotSet and uses PAM/OpenDirectory. */
        if (!hasPasscode_) return corrupted_ ? kStateLocked : kStateUnlockedSinceBoot;
        if (locked_ || corrupted_) f |= kStateLocked;
        if (unlockedSinceBoot_) f |= kStateUnlockedSinceBoot;
        return f;
    }

    uint32_t stateFlagsFor(uint32_t uid) const {
        if (corrupted_) return kStateLocked;
        if (!hasPasscode_) return kStateUnlockedSinceBoot;
""",
)
patch(
    kb,
    """    uint32_t lockState() const {
        if (corrupted_ || locked_) return kLockLocked;
        if (!hasPasscode_) return kLockDisabled;
        return kLockUnlocked;
    }

    uint32_t lockStateFor(uint32_t uid) const {
        if (corrupted_) return kLockLocked;
        if (!hasPasscode_) return kLockDisabled;
        return isLocked(uid) ? kLockLocked : kLockUnlocked;
    }
""",
    """    uint32_t lockState() const {
        if (corrupted_ || locked_) return kLockLocked;
        if (!hasPasscode_) return kLockUnlocked;
        return kLockUnlocked;
    }

    uint32_t lockStateFor(uint32_t uid) const {
        if (corrupted_) return kLockLocked;
        if (!hasPasscode_) return kLockUnlocked;
        return isLocked(uid) ? kLockLocked : kLockUnlocked;
    }
""",
)

# 2. No-passcode BioUnlock: issue the normal 30 s sls=7 token instead of clearing it.
ev = AKS / "NativeKeyStoreEvents.cpp"
patch(
    ev,
    """    if (!gKeybag.hasPasscode()) {
        __atomic_store_n(&gSoftDeviceLocked, 0u, __ATOMIC_RELEASE);
        bio_unlock_clear();
        return (int)kIOReturnSuccess;
    }
""",
    """    if (!gKeybag.hasPasscode()) {
        const uint64_t now = native_aks_keybag_now_seconds();
        __atomic_store_n(&gBioUnlockDeadlineSec, now ? now + kBioUnlockLifetimeSec : 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&gBioUnlockValid, 1u, __ATOMIC_RELEASE);
        __atomic_store_n(&gSoftDeviceLocked, 0u, __ATOMIC_RELEASE);
        return (int)kIOReturnSuccess;
    }
""",
)

# 3. Daemon: do not mark SKS/biometry unavailable solely because NO_PIN is set.
pol = DAEMON / "sheng_auth_policy.h"
patch(
    pol,
    """    if (!queried || (aks_flags & SHENG_AKS_FLAG_NO_PIN) != 0u) {
        return SHENG_SKS_UNAVAILABLE;
    }
    if ((aks_flags & SHENG_AKS_FLAG_BEEN_UNLOCKED) == 0u) {
        return SHENG_SKS_BEFORE_FIRST;
    }
""",
    """    if (!queried) {
        return SHENG_SKS_UNAVAILABLE;
    }
    if ((aks_flags & SHENG_AKS_FLAG_NO_PIN) == 0u &&
        (aks_flags & SHENG_AKS_FLAG_BEEN_UNLOCKED) == 0u) {
        return SHENG_SKS_BEFORE_FIRST;
    }
""",
)
biom = DAEMON / "sheng_biometricd.m"
patch(
    biom,
    """- (BOOL)getEnabledForUnlock
{
    struct sheng_aks_readout aks = sheng_aks_query();
    if (aks.ok && (aks.flags & SHENG_AKS_FLAG_NO_PIN) != 0) return NO;
    return (_userUnlockEnabled != 0 && _sysUnlockEnabled != 0 && _sysBiometryEnabled != 0);
}
""",
    """- (BOOL)getEnabledForUnlock
{
    struct sheng_aks_readout aks = sheng_aks_query();
    (void)aks;
    return (_userUnlockEnabled != 0 && _sysUnlockEnabled != 0 && _sysBiometryEnabled != 0);
}
""",
)
print("sheng keybag / Touch ID fix applied")
