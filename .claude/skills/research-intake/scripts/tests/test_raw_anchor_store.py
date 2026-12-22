"""Private create-once custody, hostile filesystem objects, and strict envelopes."""
import copy
import os
import stat
from unittest import mock
from tests import TempCase, URL, metadata, retain, sha
from _intake import raw_anchor_store as s


class RawStoreTests(TempCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / 'private'
        self.raw = b'Measured throughput is 8 requests per second.'

    def stored(self):
        artifact = retain(self.root, self.raw)
        return artifact, self.root / artifact['relative_path']

    def test_explicit_private_root_and_environment(self):
        self.assertIsNone(s.store_raw_bytes(self.raw, metadata()))
        with self.assertRaises(s.ArtifactUnavailable):
            s.store_raw_bytes(self.raw, metadata(), root='relative')
        artifact, path = self.stored()
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with mock.patch.dict(os.environ, {s.ROOT_ENV: str(self.root)}):
            self.assertEqual(s.read_raw_bytes(artifact), self.raw)
            self.assertEqual(s.store_raw_bytes(self.raw, metadata()), artifact)
        with self.assertRaises(s.ArtifactUnavailable):
            s.read_raw_bytes(artifact, root=self.tmp / 'missing')
        with self.assertRaises(s.ArtifactUnavailable):
            s.read_raw_bytes(artifact)

    def test_root_directory_and_file_permissions(self):
        artifact, path = self.stored()
        for target, bad_mode, good_mode in ((self.root, 0o755, 0o700),
              (self.root / 'sha256', 0o750, 0o700), (path.parent, 0o770, 0o700), (path, 0o644, 0o600)):
            with self.subTest(target=target.name):
                target.chmod(bad_mode)
                with self.assertRaises(s.ArtifactUnavailable):
                    s.read_raw_bytes(artifact, root=self.root)
                target.chmod(good_mode)
        self.assertEqual(s.read_raw_bytes(artifact, root=self.root), self.raw)

    def test_symlink_root_shard_and_file_refused(self):
        artifact, path = self.stored()
        link = self.tmp / 'root-link'
        link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(s.ArtifactUnavailable):
            s.read_raw_bytes(artifact, root=link)
        for target in (self.root / 'sha256', path.parent, path):
            moved = target.with_name(target.name + '.saved')
            target.rename(moved)
            target.symlink_to(moved, target_is_directory=moved.is_dir())
            try:
                with self.subTest(target=target.name), self.assertRaises(s.ArtifactUnavailable):
                    s.read_raw_bytes(artifact, root=self.root)
                with self.assertRaises(s.ArtifactUnavailable):
                    s.store_raw_bytes(self.raw, metadata(), root=self.root)
            finally:
                target.unlink()
                moved.rename(target)

    def test_hardlink_and_fifo_are_refused_without_blocking(self):
        artifact, path = self.stored()
        other = self.tmp / 'second-link'
        os.link(path, other)
        with self.assertRaises(s.ArtifactUnavailable):
            s.read_raw_bytes(artifact, root=self.root)
        with self.assertRaises(s.ArtifactUnavailable):
            s.store_raw_bytes(self.raw, metadata(), root=self.root)
        other.unlink()
        path.unlink()
        os.mkfifo(path, 0o600)
        real_open = os.open
        def checked_open(name, flags, *args, **kwargs):
            if str(name).endswith('.raw') and not flags & os.O_CREAT:
                self.assertTrue(flags & os.O_NONBLOCK, 'FIFO open must be nonblocking')
            return real_open(name, flags, *args, **kwargs)
        with mock.patch.object(s.os, 'open', side_effect=checked_open):
            with self.assertRaises(s.ArtifactUnavailable):
                s.read_raw_bytes(artifact, root=self.root)
            with self.assertRaises(s.ArtifactUnavailable):
                s.store_raw_bytes(self.raw, metadata(), root=self.root)

    def test_size_cap_empty_and_nonbytes_refused(self):
        self.assertEqual(s.MAX_BYTES, 20 * 1024 * 1024)
        for raw in (b'', 'text', bytearray(b'x'), b'x' * (s.MAX_BYTES + 1)):
            with self.subTest(length=len(raw)), self.assertRaises(s.ArtifactUnavailable):
                s.store_raw_bytes(raw, metadata(), root=self.root)
        raw = b'x' * s.MAX_BYTES
        artifact = retain(self.root, raw)
        self.assertEqual(s.read_raw_bytes(artifact, root=self.root), raw)

    def test_create_once_reuse_and_conflict(self):
        artifact, path = self.stored()
        before = path.stat()
        self.assertEqual(retain(self.root, self.raw), artifact)
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        path.write_bytes(b'X' * len(self.raw))
        with self.assertRaises(s.ArtifactIntegrityError):
            retain(self.root, self.raw)
        with self.assertRaises(s.ArtifactIntegrityError):
            s.read_raw_bytes(artifact, root=self.root)

    def test_exact_twelve_key_envelope_and_writer_fields(self):
        artifact, _ = self.stored()
        required = {'schema_version', 'snapshot_id', 'relative_path', 'raw_sha256', 'byte_length',
                    'entry_url', 'requested_url', 'effective_url', 'retrieved_at_utc', 'media_type',
                    'extractor_id', 'extractor_sha256'}
        self.assertEqual(set(artifact), required)
        s.validate_artifact_metadata(artifact)
        for key in required:
            bad = dict(artifact)
            del bad[key]
            with self.subTest(missing=key), self.assertRaises(s.ArtifactUnavailable):
                s.validate_artifact_metadata(bad)
        for bad in (dict(artifact, extra=1), dict(metadata(), extra=1)):
            with self.assertRaises(s.ArtifactUnavailable):
                s.validate_artifact_metadata(bad)
        with self.assertRaises(s.ArtifactUnavailable):
            s.store_raw_bytes(self.raw, dict(metadata(), extra=1), root=self.root)

    def test_envelope_types_digests_urls_media_and_utc(self):
        artifact, _ = self.stored()
        cases = dict(schema_version=[True, 2, '1'], raw_sha256=['a' * 63, 'G' * 64],
            snapshot_id=['sha256:wrong'], relative_path=['../escape'], byte_length=[True, 0, s.MAX_BYTES + 1],
            extractor_sha256=['x' * 64, '0' * 63], extractor_id=['', None],
            media_type=['application/pdf', 'application/json'],
            retrieved_at_utc=['2026-01-02', '2026-01-02T03:04:05', '2026-01-02T03:04:05+01:00', 'broken'])
        for key in ('entry_url', 'requested_url', 'effective_url'):
            cases[key] = ['http://example.test/a', 'https://u:p@example.test/a', 'https://u@example.test/a',
                          'https:///a', 'https://example.test/a b']
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(s.ArtifactUnavailable):
                    s.validate_artifact_metadata(dict(artifact, **{key: value}))
        for media in ('text/plain', 'text/html', 'application/xhtml+xml'):
            s.validate_artifact_metadata(dict(artifact, media_type=media))

    def test_tamper_and_replacement_during_read(self):
        artifact, path = self.stored()
        real_read = os.read
        replaced = False
        def replacing(fd, length):
            nonlocal replaced
            data = real_read(fd, length)
            if data and not replaced:
                replaced = True
                replacement = path.with_suffix('.new')
                replacement.write_bytes(self.raw)
                replacement.chmod(0o600)
                os.replace(replacement, path)
            return data
        with mock.patch.object(s.os, 'read', side_effect=replacing):
            with self.assertRaises(s.ArtifactIntegrityError):
                s.read_raw_bytes(artifact, root=self.root)
        self.assertTrue(replaced)
        self.assertEqual(s.read_raw_bytes(artifact, root=self.root), self.raw)
        touched = False
        def tampering(fd, length):
            nonlocal touched
            data = real_read(fd, length)
            if data and not touched:
                touched = True
                path.write_bytes(b'Y' * len(self.raw))
            return data
        with mock.patch.object(s.os, 'read', side_effect=tampering):
            with self.assertRaises(s.ArtifactIntegrityError):
                s.read_raw_bytes(artifact, root=self.root)
