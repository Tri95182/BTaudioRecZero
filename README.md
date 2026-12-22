# BTaudioRec

![Pairing, playing and choosing an output](docs/screens.png)

Makes the CardputerZero a Bluetooth speaker. The sound plays on the built-in
speaker, the 3.5 mm jack, HDMI or a USB sound card.

## Install or update

From a computer on the same network, with SSH turned on:

    ssh -t USER@IP "curl -fsSL https://raw.githubusercontent.com/Tri95182/BTaudioRecZero/main/tools/install.sh | bash"

It downloads this repo, builds the package on the device, installs it with
apt and prints a report. For the report alone, end it with
`| bash -s -- --check`.

## Use

Open it, press 4, and pair from the phone within 3 minutes. Check that both
screens show the same code, then press 8.

| Key | Does |
|---|---|
| 4 | Visible or hidden, for pairing |
| 5, 6, 7 | Previous, play or pause, next |
| 8 | Choose the output |
| F, X | Volume up, down |
| R, D | Reconnect, disconnect |
| H | Help |
| Q | Quit, and disconnect the phone |

- The top bar shows Bluetooth (blue while a phone is connected), the network,
  the battery and the clock. The clock is 12 or 24 hour as Gh0st OS is set,
  and 24 hour on stock.
- The speaker and the jack are one output: the hardware switches to the jack
  when something is plugged in.
- USB means a USB sound card or headset plugged into the device.
- The output you choose becomes the device's default for other apps too.
- LE Audio needs a radio with isochronous channels (Bluetooth 5.2, optional
  there). The built-in one hasn't got them, so sound comes over classic
  Bluetooth (A2DP). The app prefers a USB radio that offers LE Audio.

## "Bluetooth audio isn't ready"

The sound server hasn't offered itself to Bluetooth. After the first install,
restart the device. If it stays, WirePlumber is waiting for a desktop login
(seat monitoring). Gh0st OS already turns that off. On stock, put this in
`~/.config/wireplumber/wireplumber.conf.d/50-bluetooth.conf` and restart:

    wireplumber.profiles = {
      main = {
        monitor.bluez.seat-monitoring = disabled
      }
    }

## Build and check

    ./build-deb.sh

The checker is in the [Gh0st app skills](https://github.com/therezor/CardPuterZeroOS/releases/latest/download/gh0st-app-skills.zip).
Unzip them into `.claude/`, then:

    python3 .claude/skills/gh0st-app/tools/gh0st-app-check . btaudiorec_0.2.0_all.deb
