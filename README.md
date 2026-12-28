# office-sign-feed

Frames for an e-ink desk sign (800 by 480, black and white), rebuilt every 30 minutes on weekdays by a scheduled
GitHub Actions job and published with GitHub Pages:

| File | What |
|---|---|
| `live0.bin` / `live0.png` | The weather for the UT Dallas campus, from the National Weather Service |
| `live1.bin` / `live1.png` | One AI headline in the lab's own words, from official lab news feeds, filtered |
| `status.json` | When the frames were made, and what each one shows |

The `.bin` files are 1 bit per pixel, black = bit set, rows of 100 bytes. Nothing here is written by AI.
Fonts: Barlow (SIL Open Font License), downloaded from Google Fonts at build time.
