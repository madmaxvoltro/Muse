# digger

Gets the music on Muse's wanted list from Soulseek and puts it in Mono's library. What Radarr and
Sonarr are for films and series, but Muse decides what is worth having.

Runs in two places from one image:

* `python -m digger run` on a separate **download server** (`deploy/digger`), next to
  [slskd](https://github.com/slskd/slskd), the Soulseek client whose REST API it drives. slskd lives
  inside a VPN container and shares nothing.
* `python -m digger import` **next to Muse** (`--profile digger`), which takes finished albums from
  an S3 inbox into Mono.

Install: [`docs/digger-install-prompt.md`](../../docs/digger-install-prompt.md), a prompt for an
assistant on the download server.

## What happens to a wanted item

1. **Which album?** MusicBrainz says what is on it, with lengths. A song that Muse *discovered*
   or someone requested becomes its studio album (`DIGGER_DISCOVERY=track` for only the song). When
   two searches find nobody with a requested song's whole album, it gets the song alone. A song
   from a wishlist stays one song; an artist becomes their three newest albums. Wishes go before ideas.
2. **Who has it?** One folder of one peer must hold every track, by title and length (8 s of slack).
   CD-quality FLAC first, then hi-res (three times the size for no audible gain), then Apple
   Lossless. MP3/AAC from 220 kbps only after two searches without anything lossless
   (`DIGGER_LOSSLESS_TRIES`). Copies are compared: far smaller than the others is suspect,
   and the rip most people have wins a tie. Then free slot, queue and speed.
3. **Is there room?** At most `DIGGER_DAILY_GB` (30) in any 24 hours, counting failed downloads and
   what running ones may still take. Optional total limit; free disk space is always kept.
4. **Download**, with the next peer when one refuses, fails, or makes no progress for 30 minutes.
5. **Check and tag.** Size, right length, and every FLAC is decoded: it must match its own checksum
   and not have the frequency cut-off an MP3 leaves behind (then another peer gets a chance, once,
   because some real masters have it too). Then MusicBrainz' tags.
6. **S3 inbox**, with a checksum per file and the manifest last. Muse shows `grabbed`.
7. **Import** (at home): checksums again, songs Mono already has are skipped, the rest goes through
   Mono's own upload, which stores it in S3. Muse shows `in_library` and the inbox is emptied.

Not found: again after 6 hours, then 1, 3, 7 and 7 days, then `failed`. Asking again restarts it.

## Who can do what

The download server talks to strangers, so it gets as little as possible. Its Muse key opens the
wanted list without names or reasons, and nothing else. Its S3 key can add files under `inbox/`, not
read or change the library. Mono's admin token never goes there. The importer treats everything in
the inbox as untrusted.

## Limits

* Telling a converted MP3 from real lossless is an estimate. On a real track it caught MP3s of 128 to
  320 kbps, but not V0 (variable bitrate) or 256 kbps AAC.
* Mullvad has no port forwarding, so peers that can't be reached directly either are out of reach.
* Some people on Soulseek refuse users who share nothing.
* What you may download depends on the music and on where you live.

Tests: `tests/test_digger.py`, `tests/integration/test_digger_api.py`.
