# Optional questions during a check

The browser form requires only a shop or product link. It automatically detects the product and shopping country, and offers a single optional discovery-source answer: **Where did you see it?** You can answer before submitting, or during the initial check if you left it blank.

- Save an answer or skip the question.
- The initial URL checks start immediately. Answering does not delay research or require extra provider requests.
- The question window closes automatically when the initial URL checks finish, or after 90 seconds at most. On fast checks, the unfinished source selection remains a local draft; it can be carried into another explicitly submitted check. A new check is never started automatically.
- Refreshing the same browser tab resumes the same owner-scoped check through its opaque job reference. Answers already acknowledged by the service are retained.
- External security scans are an unchecked, explicit opt-in to the enabled scanners listed in the information tip. A check with an active scan, a private URL, or prefilled API context does not offer a question.
- Region overrides, notes and product clues remain accepted by the legacy API for compatibility, not requested by the current browser form.

## Privacy and processing

Every saved optional answer makes that investigation private: it cannot contribute to community statistics, be shared with guests, or use the shared research-reference cache. Skipping all questions preserves existing eligibility rules and account preferences. Private source and legacy notes stay encrypted with the owner's check and do not enter provider requests. Legacy API product identifiers may be used for fallback search only after an explicit save; they are validated, encrypted, and never treated as verified product identity. An identified original listing takes precedence over user clues. The report states when saved clues were used, not needed, or could not be used.

The server uses an additive owner-scoped intake record for question order, expiry, and completion status. Actual answers are saved through the existing encrypted context and product-hint tables. An SQLite transaction seals the final snapshot before independent research or shared evidence cache access. Closing and answering race safely, and duplicate submissions cannot overwrite an earlier accepted answer. Current queue limits, retention and worker health behavior remain unchanged.

When upgrading or rolling back, drain queued and running checks and keep web and worker on the same verified version; a legacy worker cannot participate in the new intake boundary.
