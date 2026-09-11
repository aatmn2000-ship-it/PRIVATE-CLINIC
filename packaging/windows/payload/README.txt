Shifa Clinic Suite @@VERSION@@ (@@BUILD@@)
===========================================

Thank you for installing Shifa Clinic Suite - the offline clinic
management system for @@CLINIC@@.

Starting the program
--------------------
  * Double-click the "Shifa Clinic Suite" shortcut on the Desktop, or
  * use the Start Menu:  Start > Shifa Clinic Suite > Shifa Clinic Suite.

No internet connection is needed. Nothing else needs to be installed -
the program carries its own private copy of Python and Qt inside its
folder.

Where is my data?
-----------------
All patient records live in one folder on this computer:

  C:\ProgramData\Shifa Clinic

  shifa.sqlite    the database (all records)
  vault\          the encryption keys
  backups\        automatic encrypted backups
  logs\           technical logs

Copy that folder to a USB drive to back everything up. Nothing ever
leaves this computer unless you send it yourself.

Using several computers on the clinic LAN (optional)
----------------------------------------------------
Shifa Clinic Suite can act as a small server so reception and the
doctor's room can share one database over your local network.

  * On the server computer: Settings > LAN server > Start.
  * Other computers: the clinic server appears automatically.

The first time the server starts, Windows may ask permission to allow
the program through the firewall - click "Allow access"
(Private networks). The program uses TCP port 8770 and UDP port 8771.

If the computers do not find each other, start the app once with the
option  "--offline"  cleared (it is on by default only when no network
card is present) or see docs\INSTALL.md, section "Setting up a LAN".

Removing the program
--------------------
Start > Shifa Clinic Suite > Uninstall Shifa Clinic Suite
(or Windows Settings > Apps > Shifa Clinic Suite > Uninstall).

Your patient data is KEPT when you uninstall. The uninstaller asks
first if you also want to delete it - read carefully before confirming.

Upgrading to a newer version
----------------------------
Run the new version's installer on the same computer and choose
"Repair / upgrade" when asked. Patient data is preserved.

Inside this folder
------------------
  ShifaClinicSuite.exe   the program
  runtime\               private Python 3.11 runtime (do not touch)
  site-packages\         private libraries (do not touch)
  app\                   the application code and user guides
  docs\USER_GUIDE.md     day-to-day manual for staff
  docs\INSTALL.md        full installation and LAN guide
  LICENSES\              open-source license notices

Support: this software is private property of @@CLINIC@@ and is not
for redistribution outside the clinic.
