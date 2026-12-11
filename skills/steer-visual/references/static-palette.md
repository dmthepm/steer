# Static palette (fixed hex fallback)

Use `var(--steer-*)` tokens whenever the visual goes through `steer visual render`. These fixed values are only for raster tools or anywhere CSS variables cannot reach.

| Role | Dark (Dither Carbon / Kyoto) | Light (Dither Riso) | Min contrast |
|---|---|---|---|
| Ground (full-bleed) | `#0B0B0C` / `#121520` | `#F4F1EA` | — |
| Surface / row band | `#1B1B1E` / `#20253A` | `#E9E5DB` | subtle separation |
| Hairline rule (`0.5–1px`) | `#26262A` / `#2C3248` | `#DCD6C9` | structural only |
| Primary ink | `#EDEDEA` | `#1C1B19` | `>= 13:1` (AAA) |
| Secondary / muted ink | `#8E8E93` | `#66625A` | `>= 4.5:1` (AA) |
| Single focal accent (Violet) | `#9C81F7` | `#5F3BBB` | `>= 4.5:1` |
| Watch / warn (Amber) | `#E5A95C` | `#9A5618` | `>= 4.5:1` |
| Urgent / fail (Coral) | `#F08A7B` | `#B33A2B` | `>= 4.5:1` |
| Action / info (Cobalt) | `#8AB4FA` | `#1D4ED8` | `>= 4.5:1` |

Use at most one focal accent plus neutral ink and muted tones; add coral or amber only for semantic pass/warn/fail states.
