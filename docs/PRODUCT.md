English | [繁體中文](PRODUCT.zh-TW.md)

# Product direction: install it like any other device

The team captain set this direction on 2026-11-03 for Stage II. This page records the
requirements; the design follows once the open questions below are settled.

## Who it is for

A factory owner who is not technical. They want SayGuard to be as simple as possible: plug the
UGen300 in, run one installer, open the dashboard. Every requirement below is judged from that
person's side.

## Requirements

1. **Use the cameras the factory already has.** SayGuard takes the video the factory's CCTV system
   already sends. We need to know which formats CCTV cameras and recorders usually deliver and
   support them, so the owner does not replace any camera.
2. **One installer.** A single package installs everything SayGuard needs: the dashboard, the
   UGen300 driver and any other software. Plugging a device in and running its installer is
   what everyone already understands.
3. **A dashboard that is compatible, extensible and customizable.** Working definitions, to be
   refined:
   - Compatible: works with the cameras and recorders the factory has, and with the computers and
     phones its staff use.
   - Extensible: cameras, devices and new kinds of checks can be added later without starting
     over.
   - Customizable: each factory sets its own zones, rules and alerts.

## To settle

- Which camera protocols and video formats to support first, and how the owner adds a camera
  without typing a stream address.
- Which operating system the installer targets, and whether the UGen300 driver can ship inside
  our installer or has to come from ASUS or Hailo.
- What the installer puts on the machine (driver, runtime, models, language model, dashboard) and
  how the owner opens the dashboard afterwards.
- Which compatibility, extensibility and customization features the December 19 demo shows.
