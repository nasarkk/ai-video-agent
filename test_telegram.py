import tempfile
import time
import unittest
from pathlib import Path
from telegram_bot import Store, token_hash, handle_update, deliver_previews


class FakeTelegram:
    def __init__(self):self.sent=[]
    def call(self,method,data=None,video=None):
        self.sent.append((method,data,video));return {'message_id':123}
    def message(self,chat,text):return self.call('sendMessage',{'chat_id':chat,'text':text})


class ApprovalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.store=Store(self.root/'state/bot.sqlite3');self.api=FakeTelegram()
        self.store.begin_pairing('local-pairing-code')
        self.assertTrue(self.store.pair(7,7,'local-pairing-code'))
        self.file=self.root/'preview.mp4';self.file.write_bytes(b'local-test-media')
        self.store.set('latest_source',self.file)

    def tearDown(self):
        self.store.db.close();self.tmp.cleanup()

    def prepared(self):
        job=self.store.create('test-request','A preview')
        self.store.attach(job['id'],self.file)
        deliver_previews(self.api,self.store)
        data=self.api.sent[-1][1]['reply_markup']['inline_keyboard'][0][0]['callback_data']
        _,job_id,nonce=data.split(':')
        return job_id,nonce

    def test_pairing_cannot_be_taken_over(self):
        self.assertFalse(self.store.pair(8,8,'local-pairing-code'))
        self.assertEqual(self.store.owner(),'7')

    def test_wrong_code_and_group_pairing_fail(self):
        other=Store(self.root/'other/state.sqlite3');other.begin_pairing('correct')
        self.assertFalse(other.pair(1,1,'wrong'))
        self.assertFalse(other.pair(1,-1,'correct'));other.db.close()

    def test_duplicate_requests_are_idempotent(self):
        a=self.store.create('same','Topic');b=self.store.create('same','Topic')
        self.assertEqual(a['id'],b['id'])

    def test_unauthorized_user_cannot_approve(self):
        job,nonce=self.prepared()
        self.assertEqual(self.store.decision(8,7,123,job,nonce,'approve'),'Not authorized')
        self.assertEqual(self.store.job(job)['state'],'PENDING_REVIEW')

    def test_approval_is_one_time_and_persisted(self):
        job,nonce=self.prepared()
        self.assertEqual(self.store.decision(7,7,123,job,nonce,'approve'),'APPROVED_READY')
        self.assertNotEqual(self.store.decision(7,7,123,job,nonce,'approve'),'APPROVED_READY')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM events').fetchone()[0],1)

    def test_expired_approval_fails(self):
        job,nonce=self.prepared()
        with self.store.db:self.store.db.execute('UPDATE jobs SET expires=? WHERE id=?',(time.time()-1,job))
        self.assertEqual(self.store.decision(7,7,123,job,nonce,'approve'),'Approval expired')

    def test_changed_file_requires_new_preview(self):
        job,nonce=self.prepared();self.file.write_bytes(b'changed')
        self.assertIn('Video changed',self.store.decision(7,7,123,job,nonce,'approve'))

    def test_old_version_button_fails(self):
        job,nonce=self.prepared();self.store.attach(job,self.file);deliver_previews(self.api,self.store)
        self.assertNotEqual(self.store.decision(7,7,123,job,nonce,'approve'),'APPROVED_READY')

    def test_wrong_message_fails(self):
        job,nonce=self.prepared()
        self.assertIn('Message does not match',self.store.decision(7,7,999,job,nonce,'approve'))

    def test_reject_and_changes_do_not_approve(self):
        for action,expected in [('reject','REJECTED'),('changes','CHANGES_REQUESTED')]:
            self.store.db.execute('DELETE FROM jobs');self.store.db.commit()
            job,nonce=self.prepared()
            self.assertEqual(self.store.decision(7,7,123,job,nonce,action),expected)

    def test_duplicate_update_does_not_create_second_job(self):
        update={'update_id':50,'message':{'from':{'id':7},'chat':{'id':7,'type':'private'},'text':'/make Test video'}}
        handle_update(self.api,self.store,update);handle_update(self.api,self.store,update)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM jobs').fetchone()[0],1)

    def test_unpaired_user_cannot_create_request(self):
        update={'update_id':51,'message':{'from':{'id':8},'chat':{'id':8,'type':'private'},'text':'/make Bad request'}}
        handle_update(self.api,self.store,update)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM jobs').fetchone()[0],0)


if __name__=='__main__':unittest.main()
