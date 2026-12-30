# Review only: LITEfile filing code finder design studies

**Do not merge.** These offline design studies are not production code or legal guidance. Both use invented courts, cases and code IDs. Neither can submit a filing or connect to a service. Download the HTML files and open them locally in a browser.

- [Where to choose a court](court-timing.html): compare court first, search first, document intent first, and a split layout. Try the expanded fictional catalog, a fixed court, a mismatch, and an unavailable catalog.
- [Progressive disclosure](progressive-disclosure.html): keep the confirmed scope and search visible, then compare a short set of examples plus Browse with the always-open finder. Try an exact option in a family, a failed search, scope switching, and Back from review.

The second study announces the court and stage after a scope change, even when the number of matching results stays the same. Use Node and jsdom to run the accompanying DOM checks: node --test check-progressive.cjs.

Earlier scripted comparisons favored the compact layout for direct sample choices but found an extra step for browsing outside the samples. Those trials used different fixtures. This synthetic copy is for review, not a claim about live court catalogs, usage frequency, or filer preferences. Ask participants to find a common case code and then something not in the shortlist; note errors, perceived overload, and whether they discover Browse. Human screen-reader and mobile software keyboard checks are still needed.

Verified in 390 px Chromium: all four timing variants, fixture switching, compact selection and Back, equal-count scope announcements, and no external requests or script errors.
