# Updating the Secure Boot keys in BIOS setup

Microsoft's 2011 Secure Boot certificates expire in 2026. Windows (its
servicing task) and Linux (fwupd) try to add the 2023 certificates and the
latest dbx at runtime, and **on this laptop those runtime writes freeze it**.
The same updates can be done in BIOS setup from files on a USB stick. This
procedure worked on E16F4IMS.51A and gives:

| Variable | Factory | After |
|---|---|---|
| PK | MSI NB - 2013 PK | unchanged (same PK, re-enrolled) |
| KEK | Microsoft KEK CA 2011 | + **Microsoft Corporation KEK 2K CA 2023** |
| db | Windows PCA 2011, UEFI CA 2011 (+ whatever Windows added) | + **Microsoft UEFI CA 2023** |
| dbx | as shipped or last updated | + the hashes from Microsoft's current dbx |

## Risks

- During the procedure Secure Boot is off (Setup Mode). If you stop halfway,
  the laptop still boots, but without Secure Boot.
- A wrong file can leave the laptop unable to boot with Secure Boot on.
  Recovery: *Secure Boot Support → Disabled* in setup.
- Changing db/KEK changes what the TPM measures: **BitLocker will likely ask
  for the recovery key** at the next Windows boot. Have it at hand, or suspend
  BitLocker first (`manage-bde -protectors -disable C: -RebootCount 2`).
- A dbx hash that matches a bootloader you use makes it unbootable. Check your
  ESP's bootloaders against the new hashes (most distributions' current shim
  and GRUB are fine).

## What fails in this firmware

| Operation in setup (Key Management) | Result |
|---|---|
| Append DBX (hash list) | works |
| Append DB (certificate) | **freezes**, db unchanged |
| Append KEK (certificate, or MSI-signed update) | **"Failed!"** |
| Set new DB (complete list) | works |
| Set new KEK in Setup Mode (PK deleted) | works |

Appending a certificate to db and any write checked against the PK fail, at
runtime and in setup alike. Replacing the whole db avoids the append, and in
Setup Mode (no PK) nothing is signature-checked. NVRAM space is not the
problem.

## Prepare the files (Linux)

Build them from **your current variables**: a *Set* replaces the whole
variable, so anything Windows added to your db or dbx must be in the new file.
You need `sbsigntool` (for `sbsiglist`) and `xxd`/`tail`.

```
mkdir sb && cd sb
EV=/sys/firmware/efi/efivars
GG=8be4df61-93ca-11d2-aa0d-00e098032b8c         # PK, KEK
GD=d719b2cb-3d3a-4596-a3bc-dad00e67656f         # db, dbx
MS=77fa9abd-0359-4d32-bd60-28f4e78f784b         # Microsoft owner GUID

# backup of the current state (restore with Set new ... in setup)
for v in PK-$GG KEK-$GG db-$GD dbx-$GD; do tail -c +5 $EV/$v > bak-${v%%-*}.esl; done

# certificates from https://github.com/microsoft/secureboot_objects
#   PreSignedObjects/KEK/Certificates/microsoft corporation kek 2k ca 2023.der
#   PreSignedObjects/DB/Certificates/microsoft uefi ca 2023.der
sbsiglist --owner $MS --type x509 --output kek2023.esl 'microsoft corporation kek 2k ca 2023.der'
sbsiglist --owner $MS --type x509 --output uefica2023.esl 'microsoft uefi ca 2023.der'

cat bak-KEK.esl kek2023.esl    > KEKNEW.ESL
cat bak-db.esl  uefica2023.esl > DBNEW.ESL
cp  bak-PK.esl                   PK.ESL

# dbx hashes you don't have yet, from Microsoft's dbx files in the same repo
#   PostSignedObjects/DBX/amd64/DBXUpdate.bin, and the .efiauth2 files under
#   PostSignedObjects/DBX/ (SignedByKEK2023/..., SignedByKEK2011/...)
python3 -I ../tools/mkdbxesl.py $EV/dbx-$GD DBXUpdate.bin *.efiauth2 -o DBXADD.ESL
```

Skip a certificate that `mokutil --kek` / `mokutil --db` already lists.
`mkdbxesl.py` takes only the standard SHA-256 revocation hashes, not the
Windows boot manager SVN entries or the revocation of Windows Production PCA
2011; leave those to Windows. Copy the `.ESL` files to the root of a FAT32 USB
stick, and keep the `bak-*.esl` files.

## Procedure

Prerequisite: hidden menus unlocked ([unlock-menus.md](unlock-menus.md)); Key
Management is hidden otherwise. Reboot into setup
(`systemctl reboot --firmware-setup`).

In every Key Management action: to *"Press 'Yes' to load from Factory Defaults
or 'No' to load from a file"* answer **No**, pick the file, and as format
choose **Public Key Certificate › EFI_SIGNATURE_LIST**.

1. Security › Secure Boot menu › **Secure Boot Mode: Custom** (Key Management
   only appears in Custom mode).
2. Key Management › **Append DBX** › `DBXADD.ESL`.
3. Key Management › **Set new DB** › `DBNEW.ESL` (not *Append DB*: it freezes).
4. Key Management › **Factory Default Key Provisioning: Disabled**. Otherwise
   the BIOS reinstalls MSI's 2013 keys as soon as it enters Setup Mode, undoing
   steps 2 and 3.
5. Key Management › **Delete PK**. System Mode becomes Setup; Secure Boot is
   off until step 7.
6. Key Management › **Set new KEK** › `KEKNEW.ESL`.
7. Key Management › **Set new PK** › `PK.ESL`. System Mode must show **User**.
8. Save and exit (F10). Leave Secure Boot Mode on Custom; if the BIOS ever
   offers to install the factory default keys, answer No.

The steps can be split over several boots (e.g. 2–3, then 4–7).

## Check

```
mokutil --sb-state                   # SecureBoot enabled
mokutil --kek | grep Subject:        # KEK CA 2011 + KEK 2K CA 2023
mokutil --db  | grep Subject:        # ... + Microsoft UEFI CA 2023
fwupdmgr get-devices | grep -A3 -E "KEK CA|UEFI CA|UEFI dbx"
```

On Windows, Event Viewer › System, source *TPM-WMI*: event 1808 means the keys
are up to date. If Windows keeps retrying a runtime update and freezing, stop
it (administrator PowerShell):

```
reg add HKLM\SYSTEM\CurrentControlSet\Control\Secureboot /v AvailableUpdates /t REG_DWORD /d 0 /f
schtasks /Change /TN "\Microsoft\Windows\PI\Secure-Boot-Update" /Disable
```

## Recovery

- Doesn't boot: *Secure Boot Support → Disabled* in setup, boot, investigate.
- Back to MSI's factory keys: Key Management › *Install All Factory Default
  Keys* (the 2013 set, without later updates).
- Back to your previous state: *Set new DBX / DB / KEK* (and PK, in Setup
  Mode) with the `bak-*.esl` files.
