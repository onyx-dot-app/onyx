# What the agent of an automation run reads about the page that the
# automation refreshes. It names operations, not tools: a tool's name depends
# on the model's tool family and on code mode.
PAGE_REFRESH_RUN_CONTEXT = """
This is a run of an automation that refreshes the published artifact "{name}" (library file {library_file_id}, now at version {version}).
- Load the artifact skill first: it has the steps of such a run.
- If the artifact shows data from its saved data, read the value, and write the new data with the revision that the read gave. Publish no version for that.
- Else copy the artifact's newest version into the working directory with the operation that copies a published artifact, put the new data in it, and check it as the artifact skill says. Then publish the file as the artifact's new version, with the operation that publishes this automation's artifact. Give it the version that you copied as the expected current version.
- The run is a success only when it writes this artifact's saved data or publishes a new version of this artifact. If you cannot get the new data, say why, and write and publish nothing.
- This run cannot publish a file as a new artifact. It cannot add a version to another published artifact, or read or write the saved data of another one.
""".strip()
