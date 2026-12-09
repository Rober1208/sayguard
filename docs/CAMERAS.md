English | [繁體中文](CAMERAS.zh-TW.md)

# Connecting cameras

SayGuard reads the IP cameras or NVR (network video recorder) already on site, so there are no cameras to replace and no new cables to run. All cameras are added on the dashboard; no config file to edit.

## Before you start

- The cameras (or the NVR) and the SayGuard PC are on the same network.
- Have the camera's or NVR's IP address, user name and password at hand. The installer of your CCTV usually set them; the NVR screen or the vendor's app shows them too.
- Check which brand the cameras are. SayGuard has presets for Hikvision, Dahua, Uniview, Hanwha, VIVOTEK and XMEye / white-label. Any other brand goes in as a Custom URL.

## Add one camera

1. Open the dashboard and press "＋ Add camera" at the top right of "Live cameras". It asks for the admin PIN set during installation first.
2. Pick the "Brand / Model Preset" and fill in "Camera / NVR IP", "User" and "Password". For a camera on an NVR, enter the NVR's IP and put the camera's NVR channel in "Channel".
3. Press "Test Connection". A preview picture appears when it works: check that it is the camera you meant.
4. Give it a "Name" (for example "Main gate"), pick its "Zone", and press "Add camera". While it is added, all the tiles reconnect for a moment.

Leave "Port" alone unless it was changed (the default is 554). Keep "Default to Sub-stream (recommended)" ticked: the lower-resolution sub-stream is all SayGuard needs, and it spares the NVR's bandwidth.

## Add several cameras from an NVR

With the NVR's IP, user and password filled in, leave the channel empty and press "List NVR channels". SayGuard checks the password once, then lists the NVR's channels and shows which have a picture. Tick the ones you want, name each, pick a zone, and press "Add the ticked channels".

## Don't know the IP: find ONVIF cameras

"Find ONVIF cameras" lists the cameras on the network that have ONVIF on, with a guess at the brand. Press "Use" to fill in the address, enter the user and password, and press "Test Connection". If the preset shows no picture, press "Get the ONVIF sub-stream".

Many cameras ship with ONVIF off (Hikvision from firmware v5.5.0). If none shows up, enter the IP by hand as above.

## Other brands: Custom URL

Pick "Custom URL" as the brand and enter the full stream URL from the camera's manual (starting with `rtsp://`); the user and password still go in their own fields. The Hanwha and VIVOTEK presets cover single cameras only: on an NVR of these two brands, use a Custom URL too.

## Changing things later

"Manage" at the top right of "Live cameras" renames a camera, moves it to another zone, takes a new password, or deletes it. To change the IP, delete the camera and add it again. Zone names are changed here too; they are the names you say in spoken rules.

## When it does not connect

| Message on screen | Check first |
|---|---|
| Cannot reach this IP address | The IP and port, that the camera is on the network, and that it is the same network as the PC |
| Wrong user name or password | The user name and password. Repeated mistakes lock you out: Hikvision blocks for 30 minutes after 7 wrong tries, Dahua by default locks for 5 minutes after 5 |
| Connected, but no picture: the camera has no such stream | The brand and the channel |
| Connected, but no picture: nothing at this address answered as a camera stream | The port; camera streams usually use 554 |
| Connected, but no picture (the camera may use a codec that is not supported) | Set the camera's video codec to H.264 or H.265 |

Two more things:

- Keep Hikvision's stream login at the factory Digest MD5; with SHA-256 no picture comes through.
- While face blurring is on, the test preview is pixelated as a whole; the live tile after adding blurs faces only.

Developers without a camera can try it with simulated cameras: see [CAMERA_SIMULATOR.md](CAMERA_SIMULATOR.md).
