# Discovery dimensions

Give every dimension one status: `covered` (with evidence), `decided` (with the reason), `question` (for the owner), or `n/a` (with the reason). The prompts are starting points; go further when the idea needs it.

## A. Purpose and scope
1. **Goal and problem.** What problem does this solve, and for whom? How will we know it worked (a measurable outcome)?
2. **Scope.** What exactly is in? What is explicitly out? Is this an MVP slice or the whole feature? What is the release target?
3. **Users and roles.** Every actor: end user types, family or team members by role, admins, support, guests, signed-out users, other systems. What can each one see and do?
4. **Plans and entitlements.** Free and paid tiers, trials, gated features, limits and quotas. What happens when someone hits a limit, or their plan is downgraded mid-use?

## B. Behaviour
5. **User journeys.** The happy path step by step for each role and entry point (screen, deep link, notification, widget, shortcut, API, email, admin). First-time use against repeat use.
6. **States.** Empty, loading, partial, success, error, offline, stale, locked, read-only and expired. Which of these the user sees, and what each one says.
7. **Edge cases.** Boundaries (0, max, negative, huge), duplicates, concurrency (two devices, two users at once), retries, time zones, date edges, currencies, rounding, partial failure, cancel halfway.
8. **Undo and recovery.** Can the user undo it or edit it later? What is reversible? Are deletes soft or hard? Is there an audit trail?
9. **Notifications and messaging.** Push, email, in-app and SMS. When, to whom, how often, quiet hours, opt-out, and what a tap does.

## C. Data
10. **Data model.** New and changed entities and fields, relationships, ownership (which user, workspace or tenant), indexes and volumes.
11. **Data lifecycle.** Creation, edits, retention, deletion on account delete, export, backups, and migration of existing data. Old clients reading new data.
12. **Source of truth and sync.** Server against device, caching, offline queue, conflict resolution, idempotency keys.
13. **Money and numbers.** Where money is involved: minor units, currency, rounding, FX rates, totals and reconciliation with existing balances.

## D. Platforms and UX
14. **Platforms.** Web, iOS, Android, tablet, desktop, API and admin. Platform limits: OS versions, permissions, background limits, store policies.
15. **UI placement and navigation.** Where it lives, how users find it, the impact on existing screens, discoverability, and help text.
16. **i18n and RTL.** Every language the product supports, RTL layout, number, date and currency formats, plurals, and dialects or locales of the input.
17. **Accessibility.** Screen readers (labels, roles), contrast, dynamic type, touch targets, keyboard support, reduced motion.
18. **Onboarding and help.** How a new user learns it: empty-state guidance, tips, docs, the in-app help page, and the support FAQ.

## E. Trust
19. **Security.** Auth and authorization on every new endpoint or action, input validation, injection, rate limits, abuse and spam, secrets.
20. **Privacy.** What personal data is collected, sent or stored, and where (on the device, the server, third parties). Consent, the privacy policy text, store data-safety labels, minimisation.
21. **Compliance and legal.** Store rules (App Store, Play), payment rules, regional law (GDPR, local finance rules), and terms of service.
22. **Abuse and misuse.** How a malicious or careless user could exploit it or hurt others; what limits apply.

## F. Integration and operations
23. **Dependencies.** Other features, services, third-party APIs and libraries (versions, licences, limits, cost), and what happens when one of them is down.
24. **Impact on existing behaviour.** Every caller and every shared component that changes. Backward compatibility with old app versions, and API versioning.
25. **Performance and scale.** Expected load, latency budget, battery and data use on mobile, bundle size, heavy queries.
26. **Observability.** Logs, metrics, alerts, and the admin or support view needed to debug it in production, without leaking personal data.
27. **Admin and ops.** Admin portal controls, feature flags, configuration kept in the database (not hardcoded), and kill switches.
28. **Rollout.** Feature flag, staged rollout, testers first, migration order, a rollback plan, and release notes.

## G. Proof
29. **Testing.** Unit, integration (real database), API, end-to-end (browser), device or simulator tests, regression of the touched areas, and manual owner checks. Test data must be fake.
30. **Acceptance and done.** Testable acceptance criteria for each requirement, and who signs off (the owner checks on a device or simulator).
