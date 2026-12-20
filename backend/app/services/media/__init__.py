"""RC90 WP-10 — photos and files on ``media_files`` (FLOW-016 interim register, FLOW-029).

* ``taxonomy`` — categories, statuses, relation types, default tags;
* ``storage``  — the original bytes (written once, never removed), SHA-256, type sniffing;
* ``registry`` — the new fields, duplicate detection, relations (link / unlink), the
  project gallery and the helpers other packages call (``link_file``).
"""
