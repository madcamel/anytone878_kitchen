"""Shared building blocks for host scripts, next to radio.Radio (peek / poke / call by firmware name): kit.chip (RF chip access
under its bus lock), kit.bench (borrow the radio, always give it back), kit.hackrf (HackRF signals, transmit, record),
kit.dmr (DMR calls as samples). Look here before writing a helper; add to it instead of copying one."""
