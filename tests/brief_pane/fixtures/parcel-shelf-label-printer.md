# label-printer

Tier: R0 · Size: L · Estimate: about 40 minutes (median of 9 past R0 L tasks)

## Approve

- Changes: The front desk can print, reprint and void a shelf label for each parcel from the `shelf label` command.
- Irreversible: none; a voided label stays in the list with its reason.
- Not hands-on: the scenarios with paper in a real printer, which the test bench does not have.
- Estimate: about 40 minutes (median of 9 past R0 L tasks).
- Recommend: approve.

## Goal

The front desk can print a label for every parcel that arrives, so a parcel is found by its shelf number instead of by reading each name on the shelf.

## Done means

- `shelf label print|reprint|void|list` exists, and `shelf label --help` describes each verb in one line.
- `print` gives a parcel the lowest free number on its shelf. A unit test fills a shelf, frees one place, and shows that the next parcel gets it.
- `reprint` prints the same number again and marks the label `COPY`. It never takes a second place on the shelf.
- `void` frees the place and keeps the label in `list` with the time and the reason. A unit test shows that a voided label cannot be reprinted.
- A label that the printer did not confirm is shown as `unprinted`, never as printed. Unit tests with a fake printer on a local port show this for a refused, a dropped and a slow connection.
- Labels are 62 mm wide, and a name too long for one line is cut at a space. A unit test compares the drawn label with a saved picture.
- `docs/front-desk.md` has a "Labels" section with one worked example for each verb.
- `make test` passes.

## Real-world scenarios

- A parcel arrives for a shelf with free places. The clerk runs `print`, and the label shows the shelf, the number and the name. (not hands-on: needs paper)
- The label jams. The clerk runs `reprint`, and the new label has the same number and the word `COPY`. (not hands-on: needs paper)
- The printer is switched off. `print` fails with one line that names the printer, and `list` shows the label as `unprinted`.
- The printer comes back. `reprint` prints the waiting label, and `list` shows it as printed.
- A shelf is full. `print` refuses, names the shelf, and offers the nearest shelf with a free place.
- Two clerks print for the same shelf at the same moment. Each parcel gets its own number.
- A parcel is collected. `void` frees its place, and the next parcel on that shelf takes it.
- A clerk voids the wrong label. `list` still shows it with its reason, and `print` gives the parcel a new one.
- A name is 70 letters long. The label shows as many whole words as fit, and `list` shows the full name.
- A name is written in Greek. The label shows the same letters.
- A clerk asks for a label for a parcel number that does not exist. `print` says so in one line and sends nothing to the printer.
- The program is stopped while the label prints. The next `list` shows the label as `unprinted`.
- The shelf file is from the version before this one. The first `print` reads it, and every parcel keeps its place.

Needs: no outside hosts, secrets or sign-in. The scenarios that need paper wait for the first morning at the desk.

## Out of scope

- Printing a picture or a logo on the label.
- Choosing among several printers. `print` uses the one in `shelf.toml` and fails when there is none.
- Bar codes, and scanning a label back in.
- Sending the shelf number to the person the parcel is for.
- Changing how parcels are entered, and the layout of the shelves.
- Labels for letters, which have no place on a shelf.

## Evidence to return

- The summary line of the full test run.
- The fake printer's log for `print`, `reprint` and each kind of failure.
- The drawn label for a short, a long and a Greek name.
- The PR link from `suede pr`.

## Context

- Build it in two increments on one PR. Increment 1: numbers, `list` and `void`. Increment 2: the drawing and the printer, which live under `shelf/printing/` (for example `shelf/printing/label.py`).
- Why it is slow today: the desk writes numbers on paper by hand, as the notes in `/srv/parcel-shelf/notes/desk-*/week-*.md` describe. Two parcels often get the same number, and nobody sees it until someone comes to collect.
- Model the file lock on `take_place` in `shelf/places.py`. Model the one-line failures on `cmd_arrive` in `shelf/cli.py`.
- The printer speaks plain text on port 9100. It answers `OK` when the paper is out of the slot, and nothing at all when the lid is open.
- Never send the printer a reset: it forgets its paper width, and only its own buttons can set it again.
- Number places from 1. The shelf signs start there.
- `shelf/places.py`: add only the search for the lowest free place. Leave the other functions unchanged.
- The font is the one in `shelf/fonts/`, which has Greek and Cyrillic letters.
