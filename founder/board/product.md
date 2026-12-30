# Product lens

Score: 6/10 | Vote: FUND IF

## What is strong

**The scope is genuinely disciplined.** Most MVPs at this stage are a feature list with a product attached. This one has a cut list: no reminders, no calendar views, no attachments, no time-of-day, no multi-household. Someone said no five times, and the remaining surface is small enough that one person could make it feel finished. That is the hardest thing to do at this stage and it is already done.

**Two simplicity decisions show real taste.** Date-only completions instead of timestamps remove an entire category of bugs and arguments (time zones, "was that last night or this morning", clock drift) and cost almost nothing the customer cares about. Likewise, median gap only after three dates: the app refuses to display a fake insight at n=1 and says "Not enough history" instead of inventing a number. Honest computation is craft in the part of the product nobody sees, and it is the kind of detail that survives real use.

**"Estimate, not a deadline" is the best line in the product.** It is a deliberate refusal of the guilt mechanics every habit app reaches for (streaks, red overdue badges, shame notifications). Somebody thought about how it feels to be the person who did not do the chore. That instinct is the reason to fund this.

**Correction and undo with revision history** treats the household's record as something worth getting right rather than overwriting. Invisible, unglamorous, correct.

## What would kill it (the top 3, most dangerous first)

**1. The answer lives behind an app launch, and the product deliberately removed everything that would bring anyone back.**
The question is "when were the sheets last changed?" The paper calendar answers it from across the room, with zero interaction, forever. HomeCycle answers it after: unlock phone → find icon → open → read. Reminders are out of scope, there is no home-screen surface that carries state, no digest, and the service worker is a pass-through fetch, so an installed app on a weak connection shows a network failure rather than the last thing it knew. That is the worst version of the seam: the installed icon looks like an app and behaves like a browser tab. Unless the product earns an intentional open, the household stops opening it, the data goes stale, and stale data is worse than the paper calendar because it looks authoritative while being wrong. Reminders being cut is a defensible scope call; having no replacement for the nudge at all leaves the core loop unclosed.

**2. The first five minutes are empty, and the value is two-sided.**
Signup creates a household and lands on a schedule with no tasks, no starter suggestions and no invitation in the flow. The customer's first screen says "No tasks yet"; every card they then create says "Never completed" and "Not enough history (0 dates)". The product only works after two people add tasks and log dates for weeks. The second person arrives by chat link, single use, expiring in seven days, and only after they accept do they discover what the first person expected of them. If the couple does not complete that loop in week one, the app is provably useless at exactly the moment it is being judged. Nothing in the current build makes that loop likely.

**3. The social seam is undesigned, and it is the seam this product cannot afford to get wrong.**
The app keeps a per-person ledger: "Completed by <name>" on every history row, equal permissions, and a single-tap "Remove <name>" with no confirmation. A removed member's completions become "Unattributed", and the removed person, on their next visit, gets a 404. In a two-person household this is the emotional centre of the product, and it currently reads like an audit log with a kick button. The stated second problem — sharing responsibility — is a negotiation problem, not a recording problem. HomeCycle records who did what; it does not help two people agree, and if the record is read as a scoreboard or as evidence, the second person is the one who leaves. That person is required for the product to exist.

## The questions I would ask the founder

1. Say the product in one sentence, in the customer's words. The tagline is "Care routines, remembered together", which claims two things. Which one is the thing?
2. Reminders are out of scope. What, specifically, causes the second person to open the app on a Tuesday? If the answer is "they just will", that is the whole business resting on an assumption.
3. What did the paper calendar do in under two seconds that HomeCycle now takes ten? Name it, then decide whether you can beat it or only match it.
4. Does the record need to say **who**? Would a household be better served by a product that only ever says *when*? The answer changes the product, not just the copy.
5. Who logs a completion: the person who did the chore, or the person who noticed it was done? Those are different products with different failure modes.
6. What are the first five tasks a household in your target market would add? You have one calendar photo, and the brief says the task meanings are not yet clarified. Without that list there is no starter experience, and without a starter experience the first screen stays empty.
7. Has a second person ever used this with you? What did they do in the first sixty seconds?

Open numbers, and where they get answered: whether the underlying problem is memory or negotiation (a `/founder-consumer` panel), whether attribution reads as care or as surveillance (same panel), whether this segment installs and keeps a PWA (consumer and later `/founder-marketing`), and whether anyone opens it in week two (only post-launch retention data answers this).

## If FUND IF: the conditions

1. **Make the first five minutes non-empty and two-sided.** Seed a household with a small set of editable starter routines, and put "invite the other person" inside the first-run flow rather than behind a Members page. Target state: the second person's first screen already shows the shared list with real last-done dates. Prove it with one real second person, not with the founder's own account.
2. **Put the answer where the question happens.** Log completion from the schedule card, not from a detail page; the card currently leads with median, target and suggested date while the action sits two taps away. Then decide the glanceable surface explicitly: home screen icon, a shareable "state of the house" view, or a weekly summary. If the honest answer is that nothing works without reminders, that is a scope decision to reopen, not a gap to leave.
3. **Design the social feel on purpose.** Rewrite the removal flow (confirm, explain what happens to history, never 404 a former member), decide whether per-person attribution is shown by default or only on the detail page, and strip any language that reads as debt, score or audit. The test: would the second person screenshot this to a friend, or hide it?
4. **Fix the one-sentence promise and hold the line on it.** "HomeCycle remembers when the sheets were last washed, so nobody has to ask." That is the product. "Sharing responsibility" is the outcome you hope follows; sell the sentence you can deliver.
5. **Ship the app's seams honestly.** The installable icon must not behave worse than the browser tab: cache the shell so an offline open shows the last known state and a clear "not saved" path, rather than a network error from the home screen.
