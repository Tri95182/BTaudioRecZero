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

To set up and test the microphone for calls too, end it with
`| bash -s -- --mic`.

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
| M | Mute or unmute the mic, while the phone listens |
| H | Help |
| Q | Quit, and disconnect the phone |

- The top bar shows the app's version, Bluetooth (blue while a phone is connected), the network,
  the battery and the clock. The clock is 12 or 24 hour as Gh0st OS is set,
  and 24 hour on stock.
- The speaker and the jack are one output: the hardware switches to the jack
  when something is plugged in.
- USB means a USB sound card or headset plugged into the device.
- The output you choose becomes the device's default for other apps too.
- LE Audio needs a radio with isochronous channels (Bluetooth 5.2, optional
  there). The built-in one hasn't got them, so sound comes over classic
  Bluetooth (A2DP). The app prefers a USB radio that offers LE Audio.

## Calls (being tested)

![A call: ringing, answered, mic live and muted](docs/calls.png)

In a call the device is a hands-free kit: the caller plays on the chosen
output, and the device's microphone goes to the phone. Press 8 to answer, 4 to
reject or hang up, 6 to mute, Z and C for the mic's level.

- Paired before version 0.3? Remove the device on the phone and pair again, so
  the phone learns that it can take calls.
- Call sound is phone quality both ways. Music comes back in full after.
- With something in the 3.5 mm jack, the microphone is the jack's too. Plain
  headphones have none, so the caller hears silence.
- With a computer, choose the device as the sound input there. "Mic live" shows
  once an app on the computer uses the microphone. M only mutes it.
- "Connected without the mic" means that the other side opened sound only.
  Remove the device there, and pair again.
- "Mic live" shows whenever the phone listens, for a call or another app.
- A silent call can mean that the Bluetooth chip keeps call audio to itself.
  Run the installer with `--mic`. For now that lasts until Bluetooth or the
  device restarts.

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
