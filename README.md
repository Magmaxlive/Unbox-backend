# Unbox backend

## Running tests

```bash
python manage.py test                     # everything (~10 s)
python manage.py test apps.public         # one app
python manage.py test apps.moderation.tests.test_rules_matrix
```

On Windows, use `venv\Scripts\python.exe` instead of `python`.

- Tests use Django's test runner. Nothing extra to install, and no `.env` changes needed.
- No network or AWS. S3, MediaConvert, CloudFront, oEmbed and the public-site revalidation
  call are mocked. The shared base classes override the settings that `.env` would point at real
  services, and any unmocked network call fails the test.
- Tests live in `apps/<app>/tests/`. Shared helpers (base test cases, user and content
  factories, `throttle_rates()`) are in `apps/core/tests/helpers.py`. New test cases should
  inherit from `UnboxTestCase` or `UnboxAPITestCase`.
- Throttle rates are read once when DRF loads, so `override_settings` can't change them. Use
  `with throttle_rates(public='3/minute'):` instead.
- Notifications, emails and revalidation run after the transaction commits. Wrap the action in
  `self.captureOnCommitCallbacks(execute=True)` to see them in a test.
