# Screen Recorder

Records what the goggles show, whether or not an air unit or an analog camera is linked: the menus,
the settings, the ROTORLINK console. That is what a walkthrough or a guide to the goggles' own
screens needs, and what the goggles' record button refuses to do without an aircraft.

## Use

More → ROTORLINK → Mods → **Screen Recorder**, then OK on **Record the screen**. Leave the console
with BACK and show what you want to record. To stop, open the console again (More → ROTORLINK, or
the joystick pushed left on the home screen) and switch it off. The start and the end of the
recording show the console.

Recordings are `ROTORLINK/SCREEN_0001.MP4`, `SCREEN_0002.MP4` and so on, on the SD card: H.264 in
the panel's size (1920x1080, or 1280x720 in the goggles' 720p mode), no sound. The page says which
file is being written, and after the stop how long and how large it is. The goggles' Album lists only DJI's own recordings, not these.

- Needs an SD card with 200 MB free. A recording ends by itself, and is kept, when the card is
  nearly full or taken out.
- On a PC that has the goggles connected over USB, a new file may show only after the cable is
  unplugged and plugged in again: the PC keeps the folder as it last read it.
- The files' dates are the goggles' clock, which can be wrong; the number is what to go by.
- Without an aircraft a film is small: only what changes on the screen is stored, a few MB a minute
  in the menus. With one, up to 20 Mbit/s, about 150 MB a minute.
- When an aircraft links or goes while it records, the recording goes on in the next file.

From a PC, `rl dev open screenrec` does what the switch does (`rl dev push screenrec` first, or an
install with this mod).

## How it works

- The picture has two sources. `dji_media_server` encodes the goggles' screen for the phone app; the
  recorder subscribes to that stream as a receiver of DJI's media data service, exactly as
  [Screen Cast](../screencast) does ([stream.c](stream.c); registration values under `liveview` in
  `contract/device.json`). But that service can be silent when no aircraft was linked (see below).
- While it is silent (0.8 s after the start, or 3 s without a picture later), the recorder reads the
  screen itself ([panel.c](panel.c)): what `rl dev snap` does for one screenshot, up to 30 times a
  second. The display controller's state (`/proc/display`) says which buffers are on the panel and
  how they lie there; they are read through `/dev/mem`, blended, and encoded by a small H.264
  encoder of our own ([h264enc.c](h264enc.c)), in which a block that did not change costs next to
  nothing. All of it only reads.
- The goggles' UI draws into two buffers in turn, and clears the one that left the panel at once: a
  buffer is whole for one refresh, 17 ms, while something moves. So the recorder looks every 2 ms
  for a new one, copies it out with four threads ([grab.c](grab.c)), looks again, and throws the
  copy away if the UI went on meanwhile. Where a copy takes longer than that, it is put together
  from two whole buffers: a seam between two pictures of an animation, never a half-drawn one.
- Encoding takes longer than copying, so it is done behind it, at a lower priority than the goggles'
  own programs: up to 30 copies wait, a second of an animation, in at most a quarter of the free
  memory (some 250 MB in 1080p while it records). When they are full, pictures are left out evenly.
  The film has a steady 30 pictures a second; where nothing new came, the last one is repeated.
- The service is asked again every 15 s, and as soon as it gives pictures they are used: with live
  video they cost the goggles nothing, and have all of its pictures.
- It asks nothing of DJI's recorder, runs nothing in DJI's programs and touches none of DJI's files.
- The switch runs `bin/screenrec` ([screenrec.c](screenrec.c)) for both presses. The first one takes
  the lock in the mod's run dir and records; the next finds it held and sends its holder SIGTERM, as
  `rld` does at the end of a session. `state` exists while it records: the console's switch.
- [mp4.c](mp4.c) writes the file as a fragmented MP4, at most 2 s at a time, and has it on the card
  about every 2 s, so a power loss costs the last seconds only. A normal stop adds the
  whole index and turns the fragments into plain media data, 16 bytes overwritten in place: an
  ordinary MP4 for players and editors that take no fragments.
- Each picture has the time it was shown or, from DJI's service, arrived, so a film is as long as
  the recording was, whatever the stream's rate (30 to 50 pictures a second were seen).
- A new file starts at 3900 MB (FAT32's limit is 4 GB) and when the source or the picture's size
  changes. After 30 s without a picture from either source the recording ends.
- Its lines in the ROTORLINK log (Logs on the goggles or in the web app, from `screenrec`) say what
  it did: the card, the source, the screen's planes, the first picture, each file, and at the end how
  long copying and encoding took, how many copies were spoiled, and how many pictures were repeated
  or left out.
- Host tests: [test/screenrec.test.ts](test/screenrec.test.ts), against a fake of DJI's service
  ([test/fake_mdc.c](test/fake_mdc.c)) and of the display, whose films are compared with the
  screenshot code, and against a UI that redraws its buffers 60 times a second
  ([test/fake_ui.c](test/fake_ui.c)); [test/h264enc.test.ts](test/h264enc.test.ts), the encoder against ffmpeg's
  decoder, bit for bit.

## Not yet known

0.4.0 records the menus well on the owner's goggles. Open:

- how long the goggles take to copy and to encode a picture, and how much that slows them (the log
  says the times at the end of a recording);
- a long recording, and an SD card too slow for the stream (pictures are lost up to the next key
  picture then, and the log counts them);
- an air unit that links, or analog that starts, while it records;
- recording while Screen Cast or the phone app takes the same stream.

What the versions before did on the owner's goggles:

- 0.1.0, with no aircraft linked since the start, started DJI's own recorder. It went to "recording"
  and back at each press, but no file was found on the card.
- 0.2.0, likewise, used DJI's stream alone. The service took the subscription and gave not one
  picture in 5 s, twice; Screen Cast had 45 a second from it without a drone, on other goggles. DJI's encoder is fed
  by the display controller's write-back, which its media server runs in some states only
  (`host/core/src/screen.ts`); that would explain both versions, but is not proven.
- 0.3.0 read the screen itself and recorded the menus, but some pictures were half-drawn and
  animations were not smooth. It encoded straight from the live buffer, which takes longer than a
  refresh; the same fault shows with the fake UI at 60 pictures a second.
