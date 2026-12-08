# The probe: a certificate error, and a server label that matches nothing

Part of the `ascender-bootstrap` skill's `probe` step (its `SKILL.md`, in
the folder above this one). `<repo>`, `<folder>` and the yes work as
that file says.

## A certificate error

If it fails with `CERTIFICATE_VERIFY_FAILED: self-signed certificate in
certificate chain`, the Thanos route uses the cluster's own CA (common on
OpenShift), and `prometheus.ca_bundle` in cluster.yaml must name it. Do
not run `oc` or `kubectl` to get it. Use Ascender's commands, as in "A
certificate error" in the `ascender-cluster-setup` skill:

1. Preview the one read: `ascender cluster discover ca --workspace <folder>`.
   It reads with cluster.yaml's context; add `--context <name>` if the
   preview says the context points at another cluster.
2. On the owner's yes, the same with `--confirm`. It writes the CA file and
   prints the next step with its full path.
3. Draft that step:
   `ascender cluster change draft --workspace <folder> --set-ca-bundle <full-path> --why "<reason>" --by <you>`
   It prints the change and its short code. With the owner's go (their
   reply holds the code):
   `ascender cluster change approve NAME --workspace <folder> --digest <code> --who <owner-name> --quote "<the owner's reply, word for word>"`
4. Then the probe preview again, and `--confirm` only on the owner's new
   yes.

## A server label that matches nothing

The probe also checks each pool's server label: does any vLLM series in
its namespace carry it? If a pool's label matches nothing, every question
for that pool matches nothing. Status shows this as a note; the probe step
still counts as done. Tell the owner which labels the series do carry and
the label the probe suggests. On the owner's yes, draft the fix it prints
(`ascender cluster change draft --workspace <folder> --why "<reason>" --by <you> --set-server-label POOL=LABEL=VALUE`),
then wait for the owner's go with its short code (approve it as in step 3
above), then run the probe preview again, and `--confirm` only on the
owner's new yes. If it says the label cannot be checked yet (no vLLM
series in the namespace, for example every server scaled to 0), or was not
seen (other pools' series carry the label, this pool's do not: it may have
been off), do not call the label wrong: go on, and the next probe checks
again.
