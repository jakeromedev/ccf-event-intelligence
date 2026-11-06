# Recovering missed registration satellite answers

The provider exports Metro East 1/2 and Metro North 1/2 questions with two
and three internal spaces before `Hub`. Those headers must remain distinct.
The importer and registration satellite sync now recognize these fields.
Legacy unnumbered Metro Hub answers are recovered only when unambiguous.

For previously imported batches, use the retained source JSON; no CSV re-upload
is needed. Configure the intended database and take a SQL backup first.

```sh
python scripts/repair_registration_satellites.py --batch-id BATCH_ID
python scripts/repair_registration_satellites.py --batch-id BATCH_ID --apply
```

Preview does not write. Apply fills only missing imported satellite answers,
rebuilds derived curation, retains existing directory links and dataset links,
and checks that durable manual assignments are unchanged. The caller commits
the repair in one transaction. Repeated runs skip already recovered records.
Ambiguous or missing answers remain available for review in Satellite Overview.
This operation does not modify the CSV or registration payment/AF records.

## Production after deployment

Run these commands inside the deployed app service with its production database
configuration, after taking a production SQL backup. Use the exact Event name
instead of copying local batch or directory IDs:

```sh
python scripts/repair_registration_satellites.py --event-name "B1G20 Leadership Conference"
python scripts/repair_registration_satellites.py --event-name "B1G20 Leadership Conference" --apply
```

The script also links the confirmed legacy name `B1G East Ortigas` to
`B1G East Ortigas (Cainta)` under `Metro East 2`. This applies to the imported
satellite association, including Almin John Daraug's record; individual manual
assignments retain precedence. Future imports recognize the same confirmed alias.
Raw submitted answers remain unchanged by alias linking.

The target is looked up by exact normalized Satellite and Hub names, not local
IDs. A missing/ambiguous target or conflicting configured link aborts the repair.
Apply reports Needs Mapping before/after and commits both repairs together;
failures roll back. Re-running is safe and reports zero changes when already fixed.
Preview counts describe the current database; recovered answers can create
additional satellite associations during apply.
