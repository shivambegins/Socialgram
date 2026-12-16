# Deploy Socialgram with persistent data

Use a staging service and a separate PostgreSQL database. The existing Render Free service uses temporary SQLite storage. Find a verified backup or an authorized export of the running database before deploying code or changing the existing service. A rebuild can remove the only copy of local data.

## Rehearse the migration

1. Create a PostgreSQL database and configure the staging service with its private connection URL in `DATABASE_URL`. Set `REQUIRE_POSTGRES=True` so Django stops at startup if it is configured to use SQLite.
2. Set `DEBUG=False`, a private `SECRET_KEY`, the staging hostname in `ALLOWED_HOSTS`, and its full HTTPS origin in `CSRF_TRUSTED_ORIGINS`. Set `CORS_ALLOWED_ORIGINS` if a browser frontend needs cross-origin API access.
3. Configure the existing S3 storage settings for a staging bucket. Upload a sample image and confirm it still loads after a restart. Import existing image files separately and verify their keys match the stored file names.
4. With a copy of the old database, run a migration rehearsal. Use the same code revision for export and restore. Keep the fixture private because it contains account data and password hashes.

   ```sh
   python manage.py dumpdata --all --natural-foreign --exclude contenttypes --exclude auth.permission --exclude sessions --exclude userauth.otptoken --exclude userauth.pendingsignup --output socialgram-backup.json
   ```

   Point `DATABASE_URL` at a fresh PostgreSQL target before running these commands.

   ```sh
   python manage.py migrate --noinput
   python manage.py loaddata socialgram-backup.json
   ```

5. Compare user, post, message, and group counts against the source. Verify an existing login, a feed page, a direct message, an uploaded image, and a signup code. Back up and restore PostgreSQL to a separate test target before a production switch.

## Deploy and verify

Make Django checks a required pull request check once GitHub Actions has run it. Run the data migration with writes paused and keep the source backup until verification is complete. Set the PostgreSQL and S3 configuration on the production service before starting its deployment. After Render marks the service live, check sign-in, the feed, uploads, and messaging.

The in-memory Channels layer requires one application process. Configure a shared Redis channel layer before adding processes or instances. Treat the signup throttles as per-process until a shared cache or equivalent gateway limits are in place.
