import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from servicemate.planner import OpenAICompatiblePlanner, GroqRequestError
from servicemate.logging import EventLogger
from servicemate.check_groq import check
from servicemate.config import Settings

class GroqAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name)/'events.jsonl'
        self.planner = OpenAICompatiblePlanner('synthetic-test-key','https://api.groq.com/openai/v1','openai/gpt-oss-20b',Path('servicemate/prompts/system_v2.txt'),EventLogger(self.log))
    def response(self, tokens=100):
        return {'usage':{'prompt_tokens':tokens,'completion_tokens':25},'choices':[{'finish_reason':'stop','message':{'content':'{"actions":[{"intent":"check_dues","slots":{}}]}'}}]}
    def events(self):
        return [json.loads(s) for s in self.log.read_text().splitlines() if s.strip()]
    @patch('servicemate.planner._groq_completion')
    def test_success(self, mock):
        mock.return_value=self.response()
        result=self.planner.plan('Check my maintenance dues')
        self.assertEqual(result.actions[0].intent.value,'check_dues')
        self.assertEqual(mock.call_args.args[1]['max_completion_tokens'],400)
        self.assertEqual(self.events()[-1]['status'],'ok')
    @patch('servicemate.planner._groq_completion')
    def test_forbidden(self,mock):
        mock.side_effect=GroqRequestError('HTTP 403 (model_permission_blocked_project)')
        result=self.planner.plan('Check my maintenance dues')
        self.assertTrue(result.model_id.endswith(':fallback'))
        self.assertIn('HTTP 403',self.events()[-1]['error_class'])
    @patch('servicemate.planner._groq_completion')
    def test_provider_budget_violation(self,mock):
        mock.return_value=self.response(2601)
        self.planner.plan('Check my maintenance dues')
        self.assertEqual(self.events()[-1]['budget_status'],'exceeded')
        self.assertEqual(self.events()[-1]['input_tokens'],2601)
    @patch('servicemate.planner._groq_completion')
    def test_oversized_request_never_sent(self,mock):
        self.planner.plan('x'*5000)
        mock.assert_not_called()
        self.assertEqual(self.events()[-1]['status'],'budget_rejected')
    @patch('servicemate.planner._groq_completion')
    def test_invalid_json(self,mock):
        payload=self.response(); payload['choices'][0]['message']['content']='bad JSON';mock.return_value=payload
        self.planner.plan('Check my maintenance dues')
        self.assertEqual(self.events()[-1]['status'],'fallback')
        self.assertEqual(self.events()[-1]['input_tokens'],100)
    def test_line_endings(self):
        logger=EventLogger(self.log);logger.emit('test',status='ok');logger.emit('test',status='ok')
        self.assertEqual(self.log.read_bytes().count(b'\n'),2)
        self.assertNotIn(b'\r',self.log.read_bytes())
    @patch('servicemate.planner._groq_completion')
    def test_probe(self,mock):
        mock.return_value=self.response()
        self.assertTrue(check(Settings(api_key='fake-test-key',base_url='https://api.groq.com/openai/v1',model='openai/gpt-oss-20b')))

if __name__=='__main__': unittest.main()
