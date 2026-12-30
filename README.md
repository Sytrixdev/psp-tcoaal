# The Coffin of Andy and Leyley for PSP

An unofficial PSP port of The Coffin of Andy and Leyley (versions **3.0.12** and **3.0.13**), originally created by [kotwicha](https://github.com/meetox80/psp-tcoaal) with an engine written from scratch, and updated in this fork (`SytrixDev`).

This repository contains **no game content**. You bring your own copy of the game, and the builder turns it into a
single `EBOOT.PBP` for a PSP or PPSSPP. Every image, sound and line of dialogue comes from your copy. Please
[buy the game on Steam](https://store.steampowered.com/app/2378900/); the port is useless without it.

## Changes in this fork (vs original)

| Feature | Original ([meetox80/psp-tcoaal](https://github.com/meetox80/psp-tcoaal)) | This fork (SytrixDev) |
|---|---|---|
| **Game versions** | `3.0.12` only | `3.0.12` and `3.0.13` (native, CMake, and web builder) |
| **Visual quality** | Fixed `0.375x` (`480×270`) textures and fonts | **Options → Quality**: **`PSP Mode`** *(default, `480×270` `0.375x` textures + smoothed font)* and **`PPSSPP Mode`** *(`0.75x` HD artwork/fonts + `GU_LINEAR` for phones/emulators)* |
| **Frame rate cap** | 60 FPS only | **Options → `30 FPS Mode`** (`eco30fps`) to reduce heat and power draw |
| **Audio codec** | OGG Vorbis / Tremor (`BLOCK = 1024`) | Build-time OGG → **QOA** (`stb_vorbis` + `audio_qoa`) with integer `TQOA` runtime decoder and `BLOCK = 2048` (clean audio, ~4× faster CPU mixing, smoother on iOS PPSSPP without JIT) |
| **Texture compression** | `zlib` (`flags = 1`) | **LZ4** (`flags = 9`) for much faster decompression on PSP and non-JIT emulators |
| **Engine optimizations** | `sleep_ms(4)` worker polling, per-frame allocations in map/sprites, per-frame `sceKernelDcacheWritebackAll()`, `22 MB` PSP cache | `plat::Signal` worker wakeups, `32 KB` `setvbuf` on pack reads, zero per-frame sprite/map sort allocations, cached `prefetch_ahead()`, removed redundant per-frame `sceKernelDcacheWritebackAll()`, `24 MB` PSP cache |
| **Save portability (`PC ↔ PSP`)** | None | Built-in **browser save converter (`web/`)** and CLI tool [`tools/convert_saves.py`](tools/convert_saves.py) supporting both `.rpgsave → .sav` and `.sav → .rpgsave` (`--to-pc`) |
| **`EBOOT.PBP` size** | ~170 MB | ~520–530 MB (trade-off for bundling `0.75x` HD assets and QOA audio in one universal `EBOOT.PBP`) |

## How to get it

**In the browser:** open the fork's web builder ([sytrixdev.github.io/psp-tcoaal](https://sytrixdev.github.io/psp-tcoaal/)) or run it locally with `make web-serve`. Drop in your game folder (or a `.zip` of
it), press Build, and download `EBOOT.PBP`. You can also convert saves between PC and PSP directly on the same page. Your game files never leave your computer.

**On the desktop:** run the native builder (`make run`), select your Steam folder and output directory.

Either way you end up with `PSP/GAME/TCOAAL/EBOOT.PBP`. Copy the `PSP` folder to the root of your memory stick, or
open the EBOOT in PPSSPP. Saves go into `PSP/GAME/TCOAAL/saves` and are kept when you update.

You need a PSP-2000, PSP-3000 or PSP Go with custom firmware (the PSP-1000 lacks the extra memory), or PPSSPP, and
about 530 MB free on the memory stick.

## Controls

| PSP | Action |
|---|---|
| D-pad | Move, select |
| Cross | Interact, confirm, advance text |
| Circle | Cancel |
| Triangle / Start | Menu |
| Square (hold) | Run |
| R (hold) | Fast-forward dialogue |
| L / R | Page up / down in lists |

The analog stick doesn't do anything yet. The stick on my own PSP-3000 drifts, so I can't test it properly; stick
support is planned once I've fixed mine.

## Status and plans

- **Now:** the engine plays versions 3.0.12 and 3.0.13 on real PSP hardware and in PPSSPP. It's a work in progress, so expect
  bugs; reports are welcome.
- **Voice acting:** I'm working on bringing the fan voice-over by Aster and Fenrir (from their let's plays) into the
  port. I need their approval before it goes in, so it isn't part of the port yet.
- **Mods:** mods are being ported too and will ship together with the dubbing expansion. ETA: about two weeks.

## How it works

- `engine/` is a C++ port of the RPG Maker MV runtime (maps, events, interpreter, pictures, screen effects) plus
  re-implementations of the plugins and custom systems the game uses. It runs on the PSP (GU, sceAudio) and on the
  desktop (SDL2 with a software renderer that matches the PSP output, used for testing).
- `tools/builder/` is a C99 builder that decrypts your game files, converts OGG audio to QOA, scales artwork up to `0.75x` HD with LZ4 texture compression, packs maps, events
  and dialogue, renders the game font and stores it all inside the `EBOOT.PBP` next to the prebuilt engine. It refuses
  other game versions and warns when a copy looks cracked.
- `tools/convert_saves.py` converts saves back and forth between PC (`.rpgsave`) and PSP (`.sav`) formats (use `--to-pc` for PSP → PC).
- `web/` is the in-browser builder and `PC ↔ PSP` save converter: the same C code compiled to WebAssembly alongside JavaScript save conversion.

## Building from source

You need `make`, `cmake`, a C compiler and `curl`. The PSP toolchain and zig are downloaded into `_deps/` on first use.

```
make                  # build the PSP engine and the builder for this machine
make run              # run the builder (GAME=path/to/game and OUT=folder are optional)
make desktop          # desktop test build (needs SDL2, libvorbis, zlib); make play runs it
make web              # build the in-browser builder into build/web
make release          # cross-compile the builder for Linux, Windows and macOS
make help             # every target
```

## License

All rights reserved; this is not open source. You may build and run it for your own personal use, but you may not
modify, redistribute or publish it or builds of it. That's only so the port can't be used to pirate the game or to
pass around malware under its name: every release comes from here. See [LICENSE](LICENSE), which also lists the
third-party parts and their own licenses.

The Coffin of Andy and Leyley is (c) Kit9 Studio / Nemlei. This project is not affiliated with or endorsed by them.
