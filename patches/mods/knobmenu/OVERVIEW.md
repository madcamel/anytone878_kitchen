# knobmenu mod — agent notes
- Rewrites `key_post_code` 0x11/0x12 → 0x10/0x0F inside `encoder_poll`'s two `bl key_post_wait` sites (0x0807C416/0x0807C42E) when `screen_id` is 0x0D/0x0F/0x1C: the screens where `ui_key_handler` handles Up/Down but ignores the knob. No RAM.
- Translating at the source (p14), not in p10, keeps it off scope's `ui_key_handler` hook site.
- **Testing:** `radio.py key 0x11` bypasses `encoder_poll`, so it is NOT translated. To exercise the hook on hardware, `poke` `encoder_pending_key11`/`12` (0x20001071/72) = 1.
- Verify by eye: `radio.py screen` can't show it. `menu_node`/path don't change on Up/Down (not even for a direct `menu_key_updown(1)` call); the highlighted item lives somewhere not yet found.
