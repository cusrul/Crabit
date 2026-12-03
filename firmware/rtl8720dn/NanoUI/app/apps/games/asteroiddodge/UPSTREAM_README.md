# Asteroid Dodge

Asteroid Dodge title screen

A fast-paced arcade game for the [Arduboy](https://www.arduboy.com/) where you dodge an endless stream of incoming asteroids for as long as you can survive.

I made this as a quick C++ rewrite of a game I originally wrote for the EXAPUNKS Redshift and its fantasy ISA. Due to the Arduboy platform being much more capable I also took this as an opportunity to expand upon the original game

Check out the original here: [AsteroidDodge-EXAPUNKS](https://github.com/jbc2001/AsteroidDodge-EXAPUNKS)

## Gameplay

Asteroids fly in from the left. Dodge them for as long as possible. Each second survived adds to your score. Take more than three hits and it's game over

- **D-Pad** — Move your ship
- **A/B** — Confirm / navigate menus

## Features

- Fixed seed ensures every player faces the same asteroid pattern
- 3-life system with brief invincibility on respawn
- High score saved to EEPROM and persisted between sessions
- Sound effects for hits, death, and menu navigation
- Toggleable sound from the main menu

## Building

Open `AsteroidDodge/AsteroidDodge.ino` in the Arduino IDE with the following libraries installed:

- [Arduboy2](https://github.com/MLXXXp/Arduboy2)
- [ArduboyTones](https://github.com/MLXXXp/ArduboyTones)

Select **Arduino Leonardo** as the board and upload.

## Uploading with Arduboy Cloud

If you just want to put the game on your device, you can use the included `AsteroidDodge.arduboy` package instead of building it yourself.

1. Open [Arduboy Cloud](https://cloud.arduboy.com/) in Chrome or Edge.
2. Connect your Arduboy over USB.
3. Use the Package option and select `AsteroidDodge.arduboy` from this repository.
4. Complete the flash process in the browser.

If you have an Arduboy FX, you can also add the game to your FX cart from the Cart Editor page.

## License

MIT — see `LICENSE` for details.
