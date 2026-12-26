import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app as webapp


class FakeCursor:
    def __init__(self, first=None, many=None): self.first, self.many, self.rowcount = first, many or [], 1; self.calls=[]
    def execute(self, *args): self.calls.append(args); return self
    def fetchone(self): return self.first
    def fetchall(self): return self.many


class FakeConnection:
    def __init__(self, cursors): self.cursors=list(cursors); self.committed=False
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def cursor(self): return self.cursors.pop(0)
    def commit(self): self.committed=True


class AppTests(unittest.TestCase):
    def setUp(self):
        webapp.app.config['TESTING'] = True
        self.client = webapp.app.test_client()
        webapp._connection = None
        webapp._activity.clear()
        # Never touch the real user profile while testing saved connections.
        self._tmp = tempfile.TemporaryDirectory()
        self._old_config_env = os.environ.get('SQLMON_CONFIG_PATH')
        os.environ['SQLMON_CONFIG_PATH'] = str(Path(self._tmp.name) / 'session.json')
        os.environ['SQLMON_MARKS_PATH'] = str(Path(self._tmp.name) / 'marks.json')
        os.environ['SQLMON_SCAN_PATH'] = str(Path(self._tmp.name) / 'scan.json')
        webapp._table_counts.clear()
        webapp._row_marks.clear()
        webapp._marks_loaded = False
        webapp._tracks.clear()
        webapp._scan_signatures.clear()
        webapp._scan_loaded = False
        webapp._scan_state.update({'status': 'idle', 'database': '', 'total': 0, 'done': 0,
                                   'current': '', 'changedTables': [], 'newRecords': 0,
                                   'fieldChanges': 0, 'errors': [], 'message': '',
                                   'hasResult': False})

    def tearDown(self):
        os.environ.pop('SQLMON_MARKS_PATH', None)
        os.environ.pop('SQLMON_SCAN_PATH', None)
        webapp._scan_signatures.clear()
        webapp._scan_loaded = False
        webapp._row_marks.clear()
        webapp._table_counts.clear()
        webapp._marks_loaded = False
        if self._old_config_env is None:
            os.environ.pop('SQLMON_CONFIG_PATH', None)
        else:
            os.environ['SQLMON_CONFIG_PATH'] = self._old_config_env
        self._tmp.cleanup()

    def read_config_file(self):
        path = Path(os.environ['SQLMON_CONFIG_PATH'])
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else None

    def test_home_loads(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('دیتابیس‌نگار هلو'.encode(), response.data)
        self.assertIn('id="connectForm"'.encode(), response.data)
        self.assertIn('id="scanBtn"'.encode(), response.data)

    def test_quote_identifier_escapes_closing_bracket(self):
        self.assertEqual(webapp.quote_identifier('odd]name'), '[odd]]name]')

    def test_connection_string_sql_auth_and_instance(self):
        value = webapp.connection_string({'server':'LOCAL','instance':'SQLEXPRESS','auth':'sql','username':'user','password':'p}ass','driver':'ODBC Driver 18 for SQL Server'})
        self.assertIn('SERVER={LOCAL\\SQLEXPRESS}', value)
        self.assertIn('UID={user}', value)
        self.assertIn('PWD={p}}ass}', value)
        legacy = webapp.connection_string({'server':'localhost','auth':'sql','username':'u','password':'p','encrypt':False})
        self.assertIn('Encrypt=no', legacy)

    def test_connect_requires_server(self):
        response = self.client.post('/api/connect', json={})
        self.assertEqual(response.status_code, 400)

    def test_connect_success_with_mocked_driver(self):
        connection = FakeConnection([FakeCursor(('DEV-SQL', '16.0')), FakeCursor(many=[('AppDB',), ('master',)])])
        with patch.object(webapp, 'get_connection', return_value=connection):
            response = self.client.post('/api/connect', json={'server':'localhost','auth':'sql','username':'reader','password':'secret'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['serverName'], 'DEV-SQL')
        self.assertEqual(response.json['databases'], ['AppDB', 'master'])
        self.assertNotIn('secret', response.get_data(as_text=True))

    def test_failed_connection_is_reported_without_crashing(self):
        with patch.object(webapp, 'get_connection', side_effect=RuntimeError('driver unavailable')):
            response = self.client.post('/api/connect', json={'server':'localhost','auth':'sql','username':'reader','password':'secret'})
        self.assertEqual(response.status_code, 503)
        self.assertIn('driver unavailable', response.json['error'])

    def test_update_refuses_table_without_primary_key(self):
        response = self.client.post('/api/update', json={'database':'AppDB','schema':'dbo','table':'Items','field':'Title','value':'x','description':'fix'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('کلید اصلی', response.json['error'])

    def test_update_commits_one_keyed_value_and_logs_reason(self):
        cursor = FakeCursor(first=('before',))
        conn = FakeConnection([cursor])
        metadata = [{'name':'id','type':'int','identity':True,'computed':False,'primaryKey':True},
                    {'name':'title','type':'nvarchar','identity':False,'computed':False,'primaryKey':False}]
        with patch.object(webapp, 'get_connection', return_value=conn), patch.object(webapp, 'get_table_metadata', return_value=metadata):
            response = self.client.post('/api/update', json={'database':'AppDB','schema':'dbo','table':'Items','field':'title','key':{'id':7},'value':'after','description':'اصلاح عنوان'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(conn.committed)
        self.assertEqual(response.json['oldValue'], 'before')
        self.assertEqual(cursor.calls[-1][1], ('after', 7))
        self.assertEqual(webapp._activity[-1]['description'], 'اصلاح عنوان')

    def test_update_replaces_previous_display_value_for_same_cell(self):
        metadata = [
            {'name': 'id', 'type': 'int', 'identity': True, 'computed': False, 'primaryKey': True},
            {'name': 'title', 'type': 'nvarchar', 'identity': False, 'computed': False, 'primaryKey': False},
        ]

        def save(old, new):
            connection = FakeConnection([FakeCursor(first=(old,))])
            with patch.object(webapp, 'get_connection', return_value=connection), patch.object(webapp, 'get_table_metadata', return_value=metadata):
                response = self.client.post('/api/update', json={
                    'database': 'AppDB', 'schema': 'dbo', 'table': 'Items', 'field': 'title',
                    'key': {'id': 7}, 'value': new, 'description': 'اصلاح عنوان',
                })
            self.assertEqual(response.status_code, 200)

        save('before', 'after')
        save('after', 'latest')
        self.assertEqual(len(webapp.activity_items()), 1)
        self.assertEqual(webapp.activity_items()[0]['old'], 'after')
        self.assertEqual(webapp.activity_items()[0]['new'], 'latest')

    def test_activity_keeps_only_latest_value_per_record_and_field(self):
        base = {
            'time': '2026-12-26T10:00:00+00:00', 'database': 'AppDB',
            'schema': 'dbo', 'table': 'Items', 'key': "{'id': 7}",
            'keyDisplay': 'id=7', 'description': 'اصلاح',
        }
        webapp.record_activity({**base, 'field': 'title', 'old': 'before', 'new': 'after', 'keyValue': {'id': 7}})
        webapp.record_activity({**base, 'field': 'title', 'old': 'after', 'new': 'latest', 'keyValue': {'id': 7}})
        webapp.record_activity({**base, 'field': 'title', 'old': 'other', 'new': 'other-new', 'keyValue': {'id': 8}})
        webapp.record_activity({**base, 'field': 'amount', 'old': 1, 'new': 2, 'keyValue': {'id': 7}})

        items = webapp.activity_items('AppDB', 'dbo', 'Items')
        self.assertEqual(len(items), 3)
        title_for_7 = [item for item in items if item['field'] == 'title' and item['keyValue'] == {'id': 7}]
        self.assertEqual(len(title_for_7), 1)
        self.assertEqual(title_for_7[0]['new'], 'latest')
        response = self.client.get('/api/activity?database=AppDB&schema=dbo&table=Items')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['count'], 3)
        self.assertNotIn('keyValue', response.json['activities'][0])

    def test_changed_only_rows_include_pk_and_changed_columns_only(self):
        metadata = [
            {'name': 'id', 'type': 'int', 'identity': True, 'computed': False, 'primaryKey': True},
            {'name': 'title', 'type': 'nvarchar', 'identity': False, 'computed': False, 'primaryKey': False},
            {'name': 'unchanged', 'type': 'nvarchar', 'identity': False, 'computed': False, 'primaryKey': False},
        ]
        webapp.record_activity({
            'database': 'AppDB', 'schema': 'dbo', 'table': 'Items', 'field': 'title',
            'key': "{'id': 7}", 'keyValue': {'id': 7}, 'old': 'before', 'new': 'after',
        })
        count_cursor = FakeCursor(first=(1,))
        data_cursor = FakeCursor(many=[(7, 'after')])
        connection = FakeConnection([count_cursor, data_cursor])
        with patch.object(webapp, 'get_connection', return_value=connection), patch.object(webapp, 'get_table_metadata', return_value=metadata):
            response = self.client.get('/api/rows?database=AppDB&schema=dbo&table=Items&changedOnly=true')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([column['name'] for column in response.json['columns']], ['id', 'title'])
        self.assertEqual(response.json['rows'][0]['title'], 'after')
        self.assertEqual(response.json['rows'][0]['__key'], {'id': 7})
        self.assertNotIn('[unchanged]', data_cursor.calls[0][0])
        self.assertIn('[id]=?', data_cursor.calls[0][0])

    def test_clear_activity_never_opens_database_connection(self):
        webapp.record_activity({
            'database': 'AppDB', 'schema': 'dbo', 'table': 'Items', 'field': 'title',
            'key': "{'id': 7}", 'keyValue': {'id': 7}, 'old': 'before', 'new': 'after',
        })
        with patch.object(webapp, 'get_connection', side_effect=AssertionError('database must not be touched')):
            response = self.client.post('/api/activity/clear')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['cleared'])
        self.assertFalse(response.json['databaseChanged'])
        self.assertEqual(webapp.activity_items(), [])
        report = self.client.get('/api/report.md').get_data(as_text=True)
        self.assertNotIn('after', report)

    def test_session_without_connection_reports_nothing_saved(self):
        response = self.client.get('/api/session')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['connected'])
        self.assertIsNone(response.json['config'])
        self.assertFalse(response.json['remembered'])

    def test_connect_remembers_connection_without_exposing_password(self):
        connection = FakeConnection([FakeCursor(('DEV-SQL', '16.0')), FakeCursor(many=[('AppDB',), ('master',)])])
        with patch.object(webapp, 'get_connection', return_value=connection):
            response = self.client.post('/api/connect', json={
                'server': 'localhost', 'auth': 'sql', 'username': 'reader',
                'password': 'secret', 'remember': True, 'savePassword': True,
            })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['remembered'])
        saved = self.read_config_file()
        self.assertEqual(saved['server'], 'localhost')
        self.assertEqual(saved['password'], 'secret')
        # Owner-only permissions so other users cannot read the password.
        self.assertEqual(Path(os.environ['SQLMON_CONFIG_PATH']).stat().st_mode & 0o777, 0o600)

        session = self.client.get('/api/session')
        self.assertTrue(session.json['remembered'])
        self.assertEqual(session.json['config']['username'], 'reader')
        self.assertTrue(session.json['config']['hasPassword'])
        self.assertNotIn('secret', session.get_data(as_text=True))

    def test_connect_can_skip_password_and_forget_settings(self):
        connection = FakeConnection([FakeCursor(('DEV-SQL', '16.0')), FakeCursor(many=[('AppDB',)])])
        with patch.object(webapp, 'get_connection', return_value=connection):
            self.client.post('/api/connect', json={
                'server': 'localhost', 'auth': 'sql', 'username': 'reader',
                'password': 'secret', 'remember': True, 'savePassword': False,
            })
        saved = self.read_config_file()
        self.assertEqual(saved['password'], '')

        response = self.client.post('/api/disconnect', json={'forget': True})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.read_config_file())
        self.assertIsNone(webapp._connection)

    def test_connect_without_remember_clears_saved_settings(self):
        webapp.write_saved_config({'server': 'old-host', 'auth': 'sql'})
        connection = FakeConnection([FakeCursor(('DEV-SQL', '16.0')), FakeCursor(many=[('AppDB',)])])
        with patch.object(webapp, 'get_connection', return_value=connection):
            self.client.post('/api/connect', json={
                'server': 'localhost', 'auth': 'sql', 'username': 'reader',
                'password': 'secret', 'remember': False,
            })
        self.assertIsNone(self.read_config_file())

    def test_remember_database_stores_last_database(self):
        webapp.write_saved_config({'server': 'localhost', 'auth': 'sql', 'username': 'reader'})
        response = self.client.post('/api/session/database', json={'database': 'HOLO001'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['saved'])
        self.assertEqual(self.read_config_file()['lastDatabase'], 'HOLO001')
        self.assertEqual(self.client.get('/api/session').json['lastDatabase'], 'HOLO001')

    def test_saved_connection_is_restored_at_startup(self):
        webapp.write_saved_config({
            'server': 'localhost', 'auth': 'sql', 'username': 'reader',
            'password': 'secret', 'legacy2008': True,
        })
        webapp._connection = None
        webapp.restore_saved_connection()
        try:
            self.assertEqual(webapp._connection['server'], 'localhost')
            self.assertEqual(webapp._connection['username'], 'reader')
            self.assertFalse(webapp._connection['encrypt'])
            session = self.client.get('/api/session')
            self.assertEqual(session.json['config']['server'], 'localhost')
            self.assertNotIn('secret', session.get_data(as_text=True))
        finally:
            webapp._connection = None

    def test_saved_credentials_are_never_world_readable(self):
        webapp.write_saved_config({'server': 'localhost', 'auth': 'sql', 'username': 'u', 'password': 'p'})
        mode = Path(os.environ['SQLMON_CONFIG_PATH']).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_session_reports_saved_settings_without_active_connection(self):
        webapp.write_saved_config({
            'server': 'localhost', 'auth': 'sql', 'username': 'reader',
            'password': 'secret', 'lastDatabase': 'HOLO001',
        })
        response = self.client.get('/api/session')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['connected'])
        self.assertTrue(response.json['remembered'])
        self.assertEqual(response.json['config']['server'], 'localhost')
        self.assertEqual(response.json['lastDatabase'], 'HOLO001')
        self.assertNotIn('secret', response.get_data(as_text=True))

    def test_reconnect_uses_saved_credentials_server_side(self):
        webapp.write_saved_config({
            'server': 'localhost', 'auth': 'sql', 'username': 'reader', 'password': 'secret',
        })
        webapp._connection = None
        connection = FakeConnection([FakeCursor(('DEV-SQL', '16.0')), FakeCursor(many=[('AppDB',)])])
        with patch.object(webapp, 'get_connection', return_value=connection):
            response = self.client.post('/api/session/reconnect')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['connected'])
        self.assertEqual(response.json['databases'], ['AppDB'])
        self.assertEqual(webapp._connection['password'], 'secret')
        self.assertNotIn('secret', response.get_data(as_text=True))
        webapp._connection = None

    def test_reconnect_without_saved_settings_is_rejected(self):
        response = self.client.post('/api/session/reconnect')
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.json['connected'])

    def test_reconnect_refuses_when_password_was_not_saved(self):
        webapp.write_saved_config({'server': 'localhost', 'auth': 'sql', 'username': 'reader', 'password': ''})
        response = self.client.post('/api/session/reconnect')
        self.assertEqual(response.status_code, 400)
        self.assertIn('رمز', response.json['error'])

    def watch_metadata(self):
        return [
            {'name': 'A_Code', 'type': 'varchar', 'identity': False, 'computed': False, 'primaryKey': True},
            {'name': 'A_Name', 'type': 'nvarchar', 'identity': False, 'computed': False, 'primaryKey': False},
            {'name': 'Sel_Price', 'type': 'float', 'identity': False, 'computed': False, 'primaryKey': False},
        ]

    def test_watch_finds_only_records_added_after_the_baseline(self):
        webapp._watches.clear()
        columns = self.watch_metadata()
        baseline_rows = [('0201001', 'سرویس', 0), ('0201002', 'پفک', 1500000)]
        with patch.object(webapp, 'get_connection', return_value=FakeConnection([])), \
                patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'read_key_set', side_effect=self.fake_read_key_set(baseline_rows)):
            response = self.client.post('/api/watch', json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'ARTICLE'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['baseline']['count'], 2)
        self.assertEqual(response.json['newCount'], 0)

        new_rows = baseline_rows + [('0201006', 'چی‌پس', 2000000)]
        with patch.object(webapp, 'get_connection', return_value=FakeConnection([])), \
                patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'read_key_set', side_effect=self.fake_read_key_set(new_rows)), \
                patch.object(webapp, 'describe_new_records', side_effect=self.fake_describe_records):
            response = self.client.get('/api/watch/check?database=HOLO001&schema=dbo&table=ARTICLE')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['newCount'], 1)
        self.assertEqual(len(response.json['records']), 1)
        record = response.json['records'][0]
        self.assertEqual(record['keyDisplay'], 'A_Code=0201006')
        names = [field['name'] for field in record['fields']]
        self.assertEqual(names[0], 'A_Code')
        self.assertIn('A_Name', names)
        self.assertIn('چی‌پس', [field['value'] for field in record['fields']])
        webapp._watches.clear()

    def test_watch_creates_a_baseline_when_none_exists(self):
        webapp._watches.clear()
        columns = self.watch_metadata()
        rows = [('0201001', 'سرویس', 0)]
        with patch.object(webapp, 'get_connection', return_value=FakeConnection([])), \
                patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'read_key_set', side_effect=self.fake_read_key_set(rows)):
            response = self.client.get('/api/watch/check?database=HOLO001&schema=dbo&table=ARTICLE')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['baselineCreated'])
        self.assertEqual(response.json['newCount'], 0)
        self.assertEqual(response.json['records'], [])
        webapp._watches.clear()

    def test_watch_refuses_table_without_primary_key(self):
        with patch.object(webapp, 'get_connection', return_value=FakeConnection([])), \
                patch.object(webapp, 'get_table_metadata', return_value=[
                    {'name': 'Title', 'type': 'nvarchar', 'primaryKey': False,
                     'identity': False, 'computed': False}]):
            response = self.client.post('/api/watch', json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'Notes'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('کلید اصلی', response.json['error'])

    def test_describe_new_records_builds_keyed_query_and_hides_empty_fields(self):
        cursor = FakeCursor(many=[('0201006', 'چی‌پس', None)])
        conn = FakeConnection([cursor])
        columns = self.watch_metadata()
        records = webapp.describe_new_records(
            conn, 'HOLO001', 'dbo', 'ARTICLE', ['A_Code'], columns,
            [webapp.key_token(['0201006'])],
        )
        sql, params = cursor.calls[0]
        self.assertIn('[ARTICLE]', sql)
        self.assertIn('WHERE ([A_Code]=?)', sql)
        self.assertEqual(params, ('0201006',))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['keyDisplay'], 'A_Code=0201006')
        self.assertEqual([f['name'] for f in records[0]['fields']], ['A_Code', 'A_Name'])
        self.assertEqual(records[0]['fieldCount'], 2)
        self.assertEqual(records[0]['columnCount'], 3)

    def test_detected_new_record_joins_the_changed_tables_list(self):
        webapp._watches.clear()
        webapp._activity.clear()
        columns = self.watch_metadata()
        old_rows = [('0201001', 'سرویس', 0)]
        new_rows = old_rows + [('0201006', 'چی‌پس', 2000000)]
        with patch.object(webapp, 'get_connection', return_value=FakeConnection([])), \
                patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'read_key_set', side_effect=self.fake_read_key_set(old_rows)):
            self.client.post('/api/watch', json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'ARTICLE'})
        self.assertEqual(self.client.get('/api/changes').json['tables'], [])

        with patch.object(webapp, 'get_connection', return_value=FakeConnection([])), \
                patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'read_key_set', side_effect=self.fake_read_key_set(new_rows)), \
                patch.object(webapp, 'describe_new_records', side_effect=self.fake_describe_records):
            checked = self.client.get('/api/watch/check?database=HOLO001&schema=dbo&table=ARTICLE')
            self.assertEqual(checked.json['newCount'], 1)
            # A second poll must not duplicate or re-time the same entry.
            self.client.get('/api/watch/check?database=HOLO001&schema=dbo&table=ARTICLE')

        tables = self.client.get('/api/changes').json['tables']
        self.assertEqual(len(tables), 1)
        self.assertEqual(tables[0]['table'], 'ARTICLE')
        self.assertEqual(tables[0]['fieldCount'], 1)
        change = tables[0]['changes'][0]
        self.assertEqual(change['field'], '(رکورد جدید)')
        self.assertEqual(change['keyDisplay'], 'A_Code=0201006')
        self.assertIn('چی‌پس', change['new'])
        self.assertIsNone(change['old'])
        webapp._watches.clear()
        webapp._activity.clear()

    def test_clearing_the_changed_list_keeps_watch_baseline_untouched(self):
        webapp.record_activity({
            'time': '2026-12-26T10:00:00+00:00', 'database': 'HOLO001',
            'schema': 'dbo', 'table': 'ARTICLE', 'field': 'Sel_Price',
            'key': "{'A_Code': '0201002'}", 'keyDisplay': 'A_Code=0201002',
            'keyValue': {'A_Code': '0201002'}, 'old': 0, 'new': 5,
            'description': 'اصلاح قیمت',
        })
        webapp._watches['HOLO001.dbo.ARTICLE'] = {'tokens': {'x'}, 'count': 1, 'time': 'x', 'pk': ['A_Code']}
        self.assertEqual(len(self.client.get('/api/changes').json['tables']), 1)
        response = self.client.post('/api/activity/clear')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get('/api/changes').json['tables'], [])
        self.assertIn('HOLO001.dbo.ARTICLE', webapp._watches)
        webapp._watches.clear()

    def run_detection(self, counts, records=None, top='0201006'):
        conn = FakeConnection([FakeCursor(first=(top,)) for _ in range(4)])
        with patch.object(webapp, 'read_table_counts', return_value=counts), \
                patch.object(webapp, 'read_table_columns',
                             return_value={'dbo.ARTICLE': self.watch_metadata()}), \
                patch.object(webapp, 'get_connection', return_value=conn), \
                patch.object(webapp, 'rows_above_mark', return_value=records or []), \
                patch.object(webapp, 'save_marks'):
            return self.client.get('/api/changed-tables?database=HOLO001')

    def article_rows(self, count):
        return [{'schema': 'dbo', 'name': 'ARTICLE', 'rowCount': count}]

    def article_record(self, code='0201007', name='نوشابه جدید'):
        return {
            'key': {'A_Code': code}, 'keyDisplay': f'A_Code={code}',
            'fields': [{'name': 'A_Code', 'value': code}, {'name': 'A_Name', 'value': name}],
            'fieldCount': 2, 'columnCount': 3,
        }

    def test_automatic_monitor_first_poll_only_takes_a_baseline(self):
        response = self.run_detection(self.article_rows(6))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['baselineCreated'])
        self.assertEqual(response.json['newCount'], 0)
        self.assertEqual(response.json['watchedTables'], 1)
        self.assertIn('HOLO001.dbo.ARTICLE', webapp._row_marks)

    def test_automatic_monitor_finds_a_record_added_after_the_baseline(self):
        self.run_detection(self.article_rows(6))
        webapp._activity.clear()
        found = self.run_detection(self.article_rows(7), [self.article_record()])
        self.assertEqual(found.json['newCount'], 1)
        table = found.json['tables'][0]
        self.assertEqual(table['table'], 'ARTICLE')
        self.assertEqual(table['delta'], 1)
        self.assertEqual(table['records'][0]['keyDisplay'], 'A_Code=0201007')

        changed = self.client.get('/api/changes').json['tables']
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]['table'], 'ARTICLE')
        self.assertEqual(changed[0]['changes'][0]['field'], '(رکورد جدید)')
        self.assertEqual(changed[0]['changes'][0]['keyDisplay'], 'A_Code=0201007')

    def test_automatic_monitor_finds_records_added_while_the_app_was_closed(self):
        self.run_detection(self.article_rows(6))
        self.assertTrue(webapp._row_marks)
        saved = dict(webapp._row_marks)

        # Simulate a restart: marks survive on disk, in-memory state does not.
        webapp._table_counts.clear()
        webapp._row_marks.clear()
        webapp._marks_loaded = False
        os.environ['SQLMON_MARKS_PATH'] = str(Path(self._tmp.name) / 'marks.json')
        with open(os.environ['SQLMON_MARKS_PATH'], 'w', encoding='utf-8') as handle:
            json.dump(saved, handle)
        webapp._activity.clear()

        found = self.run_detection(self.article_rows(9), [self.article_record()])
        self.assertFalse(found.json['baselineCreated'])
        self.assertEqual(found.json['newCount'], 1)

    def test_automatic_monitor_ignores_tables_that_did_not_grow(self):
        self.run_detection(self.article_rows(6))
        response = self.run_detection(self.article_rows(6))
        self.assertFalse(response.json['baselineCreated'])
        self.assertEqual(response.json['tables'], [])
        self.assertEqual(response.json['newCount'], 0)

    def test_automatic_monitor_skips_tables_without_a_comparable_key(self):
        columns = {'dbo.LOG': [
            {'name': 'a', 'type': 'int', 'primaryKey': True},
            {'name': 'b', 'type': 'int', 'primaryKey': True},
        ]}
        conn = FakeConnection([FakeCursor(first=(1,)) for _ in range(4)])
        with patch.object(webapp, 'read_table_columns', return_value=columns), \
                patch.object(webapp, 'get_connection', return_value=conn), \
                patch.object(webapp, 'save_marks'):
            with patch.object(webapp, 'read_table_counts',
                              return_value=[{'schema': 'dbo', 'name': 'LOG', 'rowCount': 3}]):
                self.client.get('/api/changed-tables?database=HOLO001')
            with patch.object(webapp, 'read_table_counts',
                              return_value=[{'schema': 'dbo', 'name': 'LOG', 'rowCount': 4}]):
                response = self.client.get('/api/changed-tables?database=HOLO001')
        self.assertEqual(response.json['newCount'], 0)
        self.assertEqual(response.json['tables'][0]['table'], 'LOG')
        self.assertIn('کلید اصلی', response.json['tables'][0]['note'])

    # ------------------------------------------------------------------
    # Full database scan
    # ------------------------------------------------------------------
    def run_scan(self, fingerprint, records=None):
        """Run one scan pass with a canned table fingerprint."""
        conn = FakeConnection([FakeCursor() for _ in range(6)])
        with patch.object(webapp, 'read_table_counts', return_value=[
                    {'schema': 'dbo', 'name': 'ARTICLE', 'rowCount': fingerprint['count']}]), \
                patch.object(webapp, 'read_table_columns',
                             return_value={'dbo.ARTICLE': self.track_columns()}), \
                patch.object(webapp, 'get_connection', return_value=conn), \
                patch.object(webapp, 'read_fingerprint', return_value=dict(fingerprint)), \
                patch.object(webapp, 'top_key', return_value='0201011'), \
                patch.object(webapp, 'rows_above_mark', return_value=records or []), \
                patch.object(webapp, 'save_scan_signatures'):
            return webapp.run_scan('HOLO001')

    def test_signature_delta_detects_new_rows_columns_and_baseline(self):
        before = {'count': 100, 'rowChecksum': 5, 'columns': {'A': 1, 'B': 2}}
        self.assertTrue(webapp.signature_delta(None, before)['baseline'])

        same = dict(before)
        self.assertFalse(webapp.signature_delta(before, same)['changed'])

        grown = {'count': 101, 'rowChecksum': 5, 'columns': {'A': 1, 'B': 2}}
        delta = webapp.signature_delta(before, grown)
        self.assertTrue(delta['changed'])
        self.assertEqual(delta['delta'], 1)
        self.assertEqual(delta['changedColumns'], [])

        edited = {'count': 100, 'rowChecksum': 9, 'columns': {'A': 1, 'B': 7}}
        delta = webapp.signature_delta(before, edited)
        self.assertTrue(delta['changed'])
        self.assertEqual(delta['delta'], 0)
        self.assertEqual(delta['changedColumns'], ['B'])
        self.assertTrue(delta['rowsChanged'])

    def test_fingerprint_sql_reads_count_and_every_column_once(self):
        cols = [{'name': 'A_Code', 'type': 'varchar'}, {'name': 'Sel_Price', 'type': 'float'}]
        sql = webapp.fingerprint_sql('dbo', 'ARTICLE', cols)
        self.assertTrue(sql.startswith('SELECT COUNT_BIG(*)'))
        self.assertIn('CHECKSUM_AGG(BINARY_CHECKSUM([A_Code], [Sel_Price]))', sql)
        self.assertIn('CHECKSUM_AGG(BINARY_CHECKSUM([Sel_Price]))', sql)
        self.assertIn('FROM [dbo].[ARTICLE]', sql)

    def test_scan_columns_skips_types_binary_checksum_cannot_handle(self):
        cols = [{'name': 'a', 'type': 'int'}, {'name': 'b', 'type': 'text'},
                {'name': 'c', 'type': 'image'}, {'name': 'd', 'type': 'nvarchar'}]
        self.assertEqual([c['name'] for c in webapp.scan_columns(cols)], ['a', 'd'])

    def test_scan_requires_an_active_connection(self):
        response = self.client.post('/api/scan', json={'database': 'HOLO001'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('وصل شوید', response.json['error'])

    def test_scan_status_is_idle_before_the_first_scan(self):
        response = self.client.get('/api/scan/status')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['status'], 'idle')
        self.assertIn('progress', response.json)

    def test_scan_reports_a_row_added_in_holoo(self):
        webapp._activity.clear()
        baseline = {'count': 150000, 'rowChecksum': 10,
                    'columns': {'A_Code': 1, 'A_Name': 2, 'Sel_Price': 3}}
        first = self.run_scan(baseline)
        self.assertEqual(first['status'], 'done')
        self.assertEqual(first['changedTables'], [])
        self.assertEqual(webapp._scan_signatures['HOLO001|dbo|ARTICLE']['mark'], '0201011')

        record = {
            'key': {'A_Code': '0201013'}, 'keyDisplay': 'A_Code=0201013',
            'fields': [{'name': 'A_Code', 'value': '0201013'}, {'name': 'A_Name', 'value': 'نئذ'}],
            'fieldCount': 2, 'columnCount': 3,
        }
        after = {'count': 150001, 'rowChecksum': 11,
                 'columns': {'A_Code': 4, 'A_Name': 5, 'Sel_Price': 3}}
        result = self.run_scan(after, records=[record])

        self.assertEqual(result['status'], 'done')
        self.assertEqual(result['newRecords'], 1)
        self.assertEqual(len(result['changedTables']), 1)
        self.assertEqual(result['changedTables'][0]['table'], 'ARTICLE')
        self.assertEqual(result['changedTables'][0]['newRecords'], 1)
        self.assertEqual(result['changedTables'][0]['changedColumns'], ['A_Code', 'A_Name'])

        changes = self.client.get('/api/changes').json['tables'][0]['changes']
        self.assertEqual(changes[0]['field'], '(رکورد جدید)')
        self.assertEqual(changes[0]['keyDisplay'], 'A_Code=0201013')
        self.assertIn('پویش', changes[0]['description'])

    def test_scan_reports_the_column_that_changed_in_a_large_table(self):
        webapp._activity.clear()
        baseline = {'count': 150000, 'rowChecksum': 10,
                    'columns': {'A_Code': 1, 'A_Name': 2, 'Sel_Price': 3}}
        self.run_scan(baseline)

        # A price edited in Holoo: row count is unchanged, only one column moved.
        after = {'count': 150000, 'rowChecksum': 88,
                 'columns': {'A_Code': 1, 'A_Name': 2, 'Sel_Price': 77}}
        result = self.run_scan(after)

        self.assertEqual(result['changedTables'][0]['changedColumns'], ['Sel_Price'])
        self.assertEqual(result['changedTables'][0]['delta'], 0)
        changes = self.client.get('/api/changes').json['tables'][0]['changes']
        self.assertEqual(changes[0]['field'], 'Sel_Price')
        self.assertEqual(changes[0]['keyDisplay'], 'پویش کامل جدول‌ها')

    def test_scan_stores_fingerprints_so_the_next_scan_compares_with_it(self):
        baseline = {'count': 5, 'rowChecksum': 1, 'columns': {'A_Code': 2}}
        self.run_scan(baseline)
        stored = webapp._scan_signatures['HOLO001|dbo|ARTICLE']
        self.assertEqual(stored['count'], 5)
        self.assertEqual(stored['columns'], {'A_Code': 2})
        self.assertTrue(stored['at'])

    def track_columns(self):
        return [
            {'name': 'A_Code', 'type': 'varchar', 'primaryKey': True},
            {'name': 'A_Name', 'type': 'nvarchar', 'primaryKey': False},
            {'name': 'Sel_Price', 'type': 'float', 'primaryKey': False},
        ]

    def start_track_for_article(self, signature=None, values=None):
        columns = self.track_columns()
        signature = signature if signature is not None else {'["0201002"]': 111}
        values = values if values is not None else {'["0201002"]': {'A_Code': '0201002', 'A_Name': 'پفک', 'Sel_Price': 1500000}}
        conn = FakeConnection([FakeCursor(first=(1,)), FakeCursor()])
        with patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'get_connection', return_value=conn), \
                patch.object(webapp, 'row_signatures', return_value=signature), \
                patch.object(webapp, 'fetch_row_values', return_value=values):
            response = self.client.post('/api/track',
                                        json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'ARTICLE'})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response

    def check_track(self, signature, values):
        columns = self.track_columns()
        conn = FakeConnection([FakeCursor() for _ in range(3)])
        with patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'get_connection', return_value=conn), \
                patch.object(webapp, 'row_signatures', return_value=signature), \
                patch.object(webapp, 'fetch_row_values', return_value=values):
            return self.client.get('/api/track/check?database=HOLO001&schema=dbo&table=ARTICLE')

    def test_tracking_detects_an_edit_with_the_changed_fields_and_values(self):
        webapp._activity.clear()
        self.start_track_for_article()
        self.assertEqual(self.client.get('/api/changes').json['tables'], [])

        # Same record, edited price in Holoo: checksum changes, values differ.
        edited = {'["0201002"]': {'A_Code': '0201002', 'A_Name': 'پفک', 'Sel_Price': 2000000}}
        response = self.check_track({'["0201002"]': 999}, edited)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(response.json['changed'], 1)
        self.assertEqual(response.json['added'], 0)
        change = response.json['changes'][0]
        self.assertEqual(change['field'], 'Sel_Price')
        self.assertEqual(change['old'], 1500000)
        self.assertEqual(change['new'], 2000000)
        self.assertEqual(change['keyDisplay'], 'A_Code=0201002')

        tables = self.client.get('/api/changes').json['tables']
        self.assertEqual(tables[0]['table'], 'ARTICLE')
        self.assertEqual(tables[0]['changes'][0]['field'], 'Sel_Price')
        self.assertEqual(tables[0]['changes'][0]['new'], 2000000)

        # A second poll without changes must not report anything again.
        again = self.check_track({'["0201002"]': 999}, edited)
        self.assertEqual((again.json['added'], again.json['changed'], again.json['removed']), (0, 0, 0))

    def test_tracking_detects_a_new_row_and_a_deleted_row(self):
        webapp._activity.clear()
        self.start_track_for_article()
        added_values = {'["0201007"]': {'A_Code': '0201007', 'A_Name': 'چی‌پس', 'Sel_Price': 2000000}}
        response = self.check_track({'["0201002"]': 111, '["0201007"]': 222}, added_values)
        self.assertEqual(response.json['added'], 1)
        self.assertEqual(response.json['changes'][0]['type'], 'insert')
        self.assertEqual(response.json['changes'][0]['keyDisplay'], 'A_Code=0201007')

        removed = self.check_track({'["0201007"]': 222}, {})
        self.assertEqual(removed.json['removed'], 1)
        self.assertEqual(removed.json['changes'][0]['field'], '(حذف رکورد)')
        fields = {change['field'] for table in self.client.get('/api/changes').json['tables']
                  for change in table['changes']}
        self.assertIn('(رکورد جدید)', fields)
        self.assertIn('(حذف رکورد)', fields)

    def test_tracking_refuses_a_table_without_a_single_primary_key(self):
        columns = [{'name': 'a', 'type': 'int', 'primaryKey': True},
                   {'name': 'b', 'type': 'int', 'primaryKey': True}]
        conn = FakeConnection([FakeCursor(first=(1,))])
        with patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'get_connection', return_value=conn):
            response = self.client.post('/api/track',
                                        json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'LOG'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('کلید اصلی', response.json['error'])

    def test_tracking_refuses_a_very_large_table(self):
        columns = self.track_columns()
        conn = FakeConnection([FakeCursor(first=(webapp.TRACK_ROW_LIMIT + 1,))])
        with patch.object(webapp, 'get_table_metadata', return_value=columns), \
                patch.object(webapp, 'get_connection', return_value=conn):
            response = self.client.post('/api/track',
                                        json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'FactorB'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('رکورد', response.json['error'])

    def test_tracking_only_keeps_the_most_recent_tables(self):
        webapp._tracks.clear()
        for index in range(webapp.TRACK_KEEP + 1):
            webapp._tracks[f'HOLO001.dbo.T{index}'] = {
                'database': 'HOLO001', 'schema': 'dbo', 'table': f'T{index}',
                'pk': 'id', 'columns': [], 'signatures': {}, 'values': {},
                'time': f'2025-01-0{index + 1}T10:00:00+00:00', 'count': 0,
            }
        self.start_track_for_article()
        self.assertLessEqual(len(webapp._tracks), webapp.TRACK_KEEP)
        self.assertIn('HOLO001.dbo.ARTICLE', webapp._tracks)
        webapp._tracks.clear()

    def test_watch_can_be_stopped(self):
        webapp._watches['HOLO001.dbo.ARTICLE'] = {'tokens': set(), 'count': 0, 'time': 'x', 'pk': ['A_Code']}
        response = self.client.delete('/api/watch', json={'database': 'HOLO001', 'schema': 'dbo', 'table': 'ARTICLE'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['stopped'])
        self.assertEqual(webapp._watches, {})

    def fake_read_key_set(self, rows):
        def inner(conn, database, schema, table):
            return {webapp.key_token([row[0]]) for row in rows}, ['A_Code'], self.watch_metadata()
        return inner

    def fake_describe_records(self, conn, database, schema, table, pk, cols, tokens):
        return [{
            'key': {'A_Code': '0201006'},
            'keyDisplay': 'A_Code=0201006',
            'fields': [
                {'name': 'A_Code', 'value': '0201006'},
                {'name': 'A_Name', 'value': 'چی‌پس'},
                {'name': 'Sel_Price', 'value': 2000000},
            ],
            'fieldCount': 3,
            'columnCount': 3,
        }]

    def test_home_exposes_the_app_version_for_the_stale_page_check(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(f'data-app-version="{webapp.APP_VERSION}"'.encode(), response.data)
        version = self.client.get('/api/version')
        self.assertEqual(version.status_code, 200)
        self.assertEqual(version.json['version'], webapp.APP_VERSION)

    def test_sidebar_changed_tables_controls_are_rendered(self):
        page = self.client.get('/').get_data(as_text=True)
        for element_id in ('sideChangedBtn', 'sideAllBtn', 'sideClearBtn', 'newRecordsModeBtn'):
            self.assertIn(f'id="{element_id}"', page)

    def test_live_status_bar_is_rendered(self):
        page = self.client.get('/').get_data(as_text=True)
        for element_id in ('liveBar', 'liveDot', 'liveTitle', 'liveDetail', 'liveMeta', 'liveCount'):
            self.assertIn(f'id="{element_id}"', page)
        self.assertIn('پایش زنده غیرفعال است', page)

    def test_html_and_assets_are_not_cached(self):
        for path in ('/', '/static/app.js'):
            response = self.client.get(path)
            try:
                self.assertIn('no-store', response.headers.get('Cache-Control', ''))
            finally:
                response.close()

    def test_report_download_is_markdown(self):
        response = self.client.get('/api/report.md')
        self.assertEqual(response.status_code, 200)
        self.assertIn('text/markdown', response.content_type)
        self.assertIn('# گزارش تغییرات'.encode(), response.data)

    def test_changes_groups_fields_under_each_changed_table(self):
        webapp.record_activity({
            'time': '2026-12-26T10:00:00+00:00', 'database': 'AppDB',
            'schema': 'dbo', 'table': 'ARTICLE', 'field': 'Sel_Price',
            'key': "{'A_Code': '0201002'}", 'keyDisplay': 'A_Code=0201002',
            'keyValue': {'A_Code': '0201002'}, 'old': 100, 'new': 1500000,
            'description': 'اصلاح قیمت',
        })
        webapp.record_activity({
            'time': '2026-12-26T11:00:00+00:00', 'database': 'AppDB',
            'schema': 'dbo', 'table': 'ARTICLE', 'field': 'A_Name',
            'key': "{'A_Code': '0201002'}", 'keyDisplay': 'A_Code=0201002',
            'keyValue': {'A_Code': '0201002'}, 'old': 'قدیم', 'new': 'پک',
            'description': 'اصلاح نام',
        })
        webapp.record_activity({
            'time': '2026-12-26T12:00:00+00:00', 'database': 'AppDB',
            'schema': 'dbo', 'table': 'Factor', 'field': 'Amount',
            'key': "{'id': 3}", 'keyDisplay': 'id=3',
            'keyValue': {'id': 3}, 'old': 5, 'new': 9, 'description': 'اصلاح مبلغ',
        })

        response = self.client.get('/api/changes')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['tableCount'], 2)
        self.assertEqual(response.json['count'], 3)
        # Newest changed table comes first.
        self.assertEqual(response.json['tables'][0]['table'], 'Factor')
        article = next(t for t in response.json['tables'] if t['table'] == 'ARTICLE')
        self.assertEqual(article['fieldCount'], 2)
        self.assertEqual(article['recordCount'], 1)
        self.assertEqual(article['lastChange'], '2026-12-26T11:00:00+00:00')
        # Fields are listed under the table with the registered value.
        by_field = {item['field']: item for item in article['changes']}
        self.assertEqual(by_field['Sel_Price']['new'], 1500000)
        self.assertEqual(by_field['A_Name']['new'], 'پک')
        self.assertNotIn('keyValue', by_field['Sel_Price'])

    def test_changes_keep_newest_first_inside_the_same_second(self):
        base = {
            'time': '2026-12-26T10:00:00+00:00', 'database': 'AppDB',
            'schema': 'dbo', 'table': 'ARTICLE', 'key': "{'A_Code': '0201002'}",
            'keyDisplay': 'A_Code=0201002', 'keyValue': {'A_Code': '0201002'},
        }
        webapp.record_activity({**base, 'field': 'Sel_Price', 'old': 1, 'new': 2, 'description': 'اول'})
        webapp.record_activity({**base, 'field': 'EndBuy_Price', 'old': 3, 'new': 4, 'description': 'دوم'})

        tables = self.client.get('/api/changes').json['tables']
        changes = tables[0]['changes']
        self.assertEqual([c['field'] for c in changes], ['EndBuy_Price', 'Sel_Price'])
        self.assertNotIn('seq', changes[0])

    def test_changes_empty_when_nothing_changed(self):
        response = self.client.get('/api/changes')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['tables'], [])
        self.assertEqual(response.json['count'], 0)

    def test_report_groups_fields_under_each_table(self):
        webapp.record_activity({
            'time': '2026-12-26T10:00:00+00:00', 'database': 'AppDB',
            'schema': 'dbo', 'table': 'ARTICLE', 'field': 'Sel_Price',
            'key': "{'A_Code': '0201002'}", 'keyDisplay': 'A_Code=0201002',
            'keyValue': {'A_Code': '0201002'}, 'old': 100, 'new': 1500000,
            'description': 'اصلاح قیمت',
        })
        report = self.client.get('/api/report.md').get_data(as_text=True)
        self.assertIn('## dbo.ARTICLE (AppDB)', report)
        self.assertIn('Sel_Price', report)
        self.assertIn('1500000', report)


if __name__ == '__main__': unittest.main()
