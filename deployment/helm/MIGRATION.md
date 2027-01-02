# Chart migration guide

Breaking changes between Onyx Helm chart versions and what to do about them.

## chart 0.8.x → 0.9.x

### What changed

MinIO no longer publishes images, so chart 0.9.0 adds `objectStore`, an
in-cluster S3 store that runs SeaweedFS. It replaces the bundled MinIO. When
`minio.enabled` is true, the chart runs both stores during the move:

- The app writes new files to the object store and to MinIO. A failed MinIO
  write only logs a warning, so MinIO trouble never blocks an upload.
- A read that misses the object store falls back to MinIO.
- A delete removes the file from both stores.
- The `<fullname>-legacy-minio-copy-<hash>` Job copies every MinIO object into
  the object store. It never replaces a file the app wrote. It replaces an
  object only when a 0.8.x pod wrote a newer version after a rollback.

In chart 0.9.0 the MinIO subchart only gains a keep annotation on its PVC, so its
pod does not restart. Chart 0.18.3 lowers its memory request from 16Gi to 1Gi,
which restarts the pod one time. During this restart, the app cannot read a file
that is not yet in the object store. The app pods roll out as in a normal
upgrade.

Installs with `minio.enabled: false` (external S3, GCS or Azure) do not change.
`objectStore.enabled` follows `minio.enabled` when you do not set it.

### Before you upgrade

- **Image version:** chart 0.9.0 needs the Onyx release that ships it. With
  `--reuse-values`, set `global.version` to that release as well. An older
  image cannot read MinIO files through the object store.
- **Air-gapped registries:** mirror `chrislusf/seaweedfs` (the tag and digest
  are in the chart's `onyx.objectStore.values` helper) and set
  `objectStore.image.repository`.
- **Storage:** the new PVC `<fullname>-object-store` uses the size and storage
  class of `minio.persistence` by default. It must hold all MinIO data. Set
  `objectStore.persistence` to change this.
- **Pod security:** the object store runs as UID 1000 with a read-only root
  file system and no capabilities, so it passes the `restricted` Pod Security
  Standard. On OpenShift, set `objectStore.podSecurityContext: {}` so the
  cluster assigns the UID.
- **Credentials:** the object store uses the `s3_aws_access_key_id` and
  `s3_aws_secret_access_key` keys of `auth.objectstorage` as its admin keys.
  You do not need new secrets.

### Upgrade

Run `helm upgrade` as usual. `--reuse-values`, ArgoCD, Flux and rendered
manifests all work. The copy is a plain Job rather than a Helm hook, so
`helm upgrade` does not wait for it to finish.

Watch the copy:

```bash
kubectl logs -f -n <namespace> -l app=legacy-minio-copy
```

The Job ends with `Legacy MinIO copy complete`. It finishes only after a pass
copies nothing and `objectStore.legacyCopy.settleSeconds` (600 by default) have
passed, so it also copies files from pods that were still on 0.8.x. If objects
fail to copy, the Job retries and then fails with the keys in its log. The app
keeps serving from both stores in the meantime. After fixing the cause, delete
the failed Job and upgrade again to rerun it. A chart upgrade that changes the
Job's spec runs the copy again, which skips every object already copied.

### Rollback

`helm rollback` to 0.8.x points the app back at MinIO. MinIO has every file,
including files uploaded after the upgrade, because 0.9.x writes to both
stores. The `<fullname>-object-store` PVC stays, and the next upgrade continues
the move.

`helm rollback` does not change the database schema. A 0.8.x API server fails
to start on the 0.9.x schema with `Can't locate revision`. Only the 0.9.x image
has the migrations to downgrade it. Roll back in this order:

1. If MinIO had an outage after the copy Job completed, delete the Job and
   upgrade again, and wait for it to complete. A file written or deleted while
   MinIO was unavailable reaches MinIO only when the copy Job runs.
2. Downgrade the schema from a 0.9.x pod. This deletes data that only 0.9.x
   stores, such as child chat sessions, OAuth grants and tokens that Onyx
   issued, and personal MCP and OpenAPI tool preferences.

   ```bash
   kubectl exec -n <namespace> deploy/<fullname>-api-server -- \
     alembic downgrade 25053020dd5a
   ```

   `25053020dd5a` is the last migration of Onyx v4.9. For another release, get
   it with `docker run --rm onyxdotapp/onyx-backend:<version> alembic heads`.
3. Roll back immediately. The app returns errors until the 0.8.x pods are
   ready. A 0.9.x API pod that restarts before then upgrades the schema again.

   ```bash
   helm rollback -n <namespace> <release> <revision>
   ```

If you ran `helm rollback` first, the 0.8.x API pod restarts in a loop. The
0.9.x pod keeps serving without the object store, so file reads fail. Run the
step 2 command. `kubectl exec` picks the ready pod, which is the 0.9.x one.
The 0.8.x pod starts on its next restart.

### Retire MinIO

You can stop using MinIO once the copy Job completes, without waiting for a
later release. After that, a rollback to 0.8.x no longer sees files uploaded
since.

1. Once no pod runs 0.8.x, retire MinIO from an API server pod:

   ```bash
   kubectl exec -n <namespace> deploy/<fullname>-api-server -- \
     python -m onyx.file_store.legacy_copy --retire
   ```

   It copies anything left, waits a quiet minute, and checks that nothing
   reached MinIO alone in that time. If something did, a 0.8.x pod is still
   running, so it fails and MinIO stays in use. Otherwise it writes a marker to
   the object store, and within a minute every pod stops writing to MinIO,
   with no restart.
2. Set `minio.enabled: false` and `objectStore.enabled: true`, then upgrade.
   MinIO stops and the app pods roll out without downtime. From chart 0.9.21,
   the upgrade keeps the MinIO PVC and marks it
   `helm.sh/resource-policy: keep`, also with `--reuse-values`. On an earlier
   0.9.x chart, add the annotation by hand before this upgrade, or Helm deletes
   the PVC:

   ```bash
   kubectl annotate pvc -n <namespace> <fullname>-minio \
     helm.sh/resource-policy=keep --overwrite
   ```
3. Delete the MinIO PVC when you no longer need that data. Helm does not delete
   it, and `helm uninstall` leaves it too:

   ```bash
   kubectl delete pvc -n <namespace> <fullname>-minio
   ```

New installs set `minio.enabled: false` and `objectStore.enabled: true`.

## chart 0.4.x → 0.5.x

### Vespa removal

Chart 0.5.0 removed the bundled `charts/vespa/` subchart. Earlier chart
versions installed Vespa as a `da-vespa` StatefulSet. Onyx no longer uses
Vespa. OpenSearch is the only document index.

A `helm upgrade` from 0.4.x deletes the `da-vespa` StatefulSet. Its PVC
(`vespa-storage-da-vespa-0`) stays. Onyx does not read the Vespa data, so
re-index your connectors into OpenSearch after the upgrade. Delete the PVC
when you no longer need it.

### `celery-worker-scheduled-tasks` deployment

Chart 0.5.x added a `celery-worker-scheduled-tasks` Deployment that runs
the `onyx.background.celery.versioned_apps.scheduled_tasks` celery app.
That app exists only in `onyxdotapp/onyx-backend` images cut after the
"scheduled tasks v1" change. If you upgrade the chart without bumping the
backend image, the deployment will crash-loop with:

```
Error: Unable to load celery application.
The module onyx.background.celery.versioned_apps.scheduled_tasks was not
found.
```

The deployment is already gated on its `replicaCount`. If your image is
too old, disable it explicitly in your values:

```yaml
celery_worker_scheduled_tasks:
  replicaCount: 0
```

The scheduled-tasks worker is only required if you use Onyx's craft /
sandbox feature; otherwise it is safe to leave disabled.
