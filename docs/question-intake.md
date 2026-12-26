# Optional questions during a check

A shopper starts a check by entering a public shop or product link and selecting a shopping country. During the initial checks, ShopSleuth may offer one question at a time about where the item was seen, a note, or publicly listed product identifiers. Questions are optional, and their order varies by check. Brand is only requested after another product identifier is available.

- Save an answer, skip the current question, or choose **No more questions**.
- The initial URL checks start immediately. Questions do not delay research or require extra provider requests.
- The question window closes automatically when the initial URL checks finish, or after 90 seconds at most. On fast checks, there may be little or no time for questions. If you are still typing, copy your unsaved draft; it is not silently applied to the completed report. A new check is never started automatically.
- Refreshing the same browser tab resumes the same owner-scoped check through its opaque job reference. Answers already acknowledged by the service are retained.
- Active security scans retain their separate explicit consent. A check with an active scan, a private URL, or prefilled API context does not offer questions.

## Privacy and processing

Every saved optional answer makes that investigation private: it cannot contribute to community statistics, be shared with guests, or use the shared research-reference cache. Skipping all questions preserves existing eligibility rules and account preferences. Private source and notes stay encrypted with the owner's check and do not enter provider requests. Public product identifiers may be used for fallback search only after an explicit save; they are validated, encrypted, and never treated as verified product identity. An identified original listing takes precedence over user clues. The report states when saved clues were used, not needed, or could not be used.

The server uses an additive owner-scoped intake record for question order, expiry, and completion status. Actual answers are saved through the existing encrypted context and product-hint tables. An SQLite transaction seals the final snapshot before independent research or shared evidence cache access. Closing and answering race safely, and duplicate submissions cannot overwrite an earlier accepted answer. Current queue limits, retention and worker health behavior remain unchanged.

When upgrading or rolling back, drain queued and running checks and keep web and worker on the same verified version; a legacy worker cannot participate in the new intake boundary.
