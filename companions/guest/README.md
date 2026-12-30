# Guest links: the door

People from outside talk to one agent by a link, each in a chat of their own.
Off by default. Installed by `companions/guest.sh`; `install-on.sh --guest-links` turns it on.

- `server.mjs` serves the page and passes three calls to core-api. No dependencies.
- systemd holds the TCP port and hands it over; the process itself has no network
  (`PrivateNetwork`), so a broken door reaches core-api only by the guests' socket,
  where nothing but the guests' calls exists.
- The page links the Smart Node UI kit from the Studio's directory.

Tests: `node --test companions/guest/test/*.mjs`
