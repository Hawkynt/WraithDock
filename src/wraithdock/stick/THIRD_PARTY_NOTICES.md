# Third-party notices

## eff_large_wordlist.txt

The word column of the EFF Large Wordlist for Passphrases, used verbatim for generated diceware
passphrases (PRD-02 IMG-25).

- Source: <https://www.eff.org/files/2016/07/18/eff_large_wordlist.txt>
  (SHA-256 `addd35536511597a02fa0a9ff1e5284677b8883b83e986e43f15a3db996b903e`)
- Author: Electronic Frontier Foundation, Joseph Bonneau, 2016
- Licence: Creative Commons Attribution 3.0 United States (CC BY 3.0 US),
  <https://creativecommons.org/licenses/by/3.0/us/>
- Change: the dice-roll column was dropped; words and order are unchanged.

## world.json

The land outlines of the wizard's timezone map (PRD-02, wizard page 6).

- Source: Natural Earth 1:110m Physical Vectors, Land (fetched 2026-12-10),
  <https://github.com/nvkelso/natural-earth-vector/blob/master/geojson/ne_110m_land.geojson>
  (SHA-256 `9e0729ee253ca7d7a5c4ae9395fb1902264c5377c52e224d13dd85010e2835d9`)
- Authors: Tom Patterson, Nathaniel Vaughn Kelso and the Natural Earth contributors
- Licence: public domain, <https://www.naturalearthdata.com/about/terms-of-use/>
- Change: only each polygon's outer ring is kept, coordinates rounded to 0.1 degree and stored
  as integers (tenths of a degree).
