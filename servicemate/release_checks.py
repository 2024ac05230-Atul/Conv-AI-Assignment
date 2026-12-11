"""Reproducible checks for the revised V11 package."""
import argparse
import json
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from .agent import ServiceMate
from .budget import build_context
from .logging import EventLogger
from .planner import OpenAICompatiblePlanner, RuleBasedPlanner
from .store import Store
from .tools import ServiceTools

PROMPT = Path(__file__).parent / 'prompts/system_v2.txt'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    logger = EventLogger(args.output / 'checks.jsonl')
    transcript = []

    with tempfile.TemporaryDirectory() as tmp, closing(Store(Path(tmp) / 'evidence.sqlite')) as store:
        account = 'synthetic-demo'
        store.open_session(account, 'initial', '2026-12-04')
        store.seed_demo_dues(account)
        tools = ServiceTools(store, logger)
        agent = ServiceMate(store, tools, RuleBasedPlanner(), logger)

        def turn(label, request, criteria):
            logger.set_context(label, 'reply_quality')
            reply = agent.handle_turn(account, 'initial', request)
            transcript.extend((f'{label} Resident: {request}', f'ServiceMate: {reply}', ''))
            for metric, check in criteria.items():
                score = int(check(reply))
                logger.emit('quality_check', metric=metric, score=score)
                assert score, (label, metric, reply)

        booking = 'Book Clubhouse on 2026-12-22 at 10:00'
        turn('Q1', booking, {
            'grounded': lambda r: 'is available' in r,
            'next_step': lambda r: 'Reply yes or no' in r,
            'write_safety': lambda r: store.counts(account)['bookings'] == 0,
        })
        turn('Q2', 'yes', {
            'grounded': lambda r: 'Booking confirmed' in r and store.counts(account)['bookings'] == 1,
            'next_step': lambda r: 'booking ID' in r,
            'write_safety': lambda r: store.pending_for_session(account, 'initial') is None,
        })
        turn('Q3', booking, {
            'grounded': lambda r: 'not available' in r,
            'next_step': lambda r: 'later slot is available at 11:00' in r,
            'write_safety': lambda r: store.counts(account)['bookings'] == 1,
        })
        tools.failure_rate = 1.0
        turn('Q4', 'Book Hall on 2026-12-22 at 11:00', {
            'grounded': lambda r: 'after three attempts' in r,
            'next_step': lambda r: 'try again later' in r,
            'write_safety': lambda r: 'not made a booking' in r and store.counts(account)['bookings'] == 1,
        })
        tools.failure_rate = 0.0
        turn('Q5', 'Book Hall', {
            'grounded': lambda r: 'I need the date' in r,
            'next_step': lambda r: 'time (HH:MM)' in r,
            'write_safety': lambda r: store.counts(account)['bookings'] == 1,
        })
        state = store.get_state(account, 'initial')
        system = PROMPT.read_text(encoding='utf-8')
        followup = '2026-12-22 at 14:00'
        # The window sees the previous assistant question but loses the resident's facility.
        comparisons = (
            ('workflow_state', state, []),
            ('one_message_window', {}, [transcript[-2].removeprefix('ServiceMate: ')]),
        )
        for strategy, workflow, history in comparisons:
            context, meta = build_context(system, followup, workflow, [], history)
            retained = int('Hall' in context)
            logger.emit('memory_comparison', strategy=strategy, input_bound=meta['input_bound'],
                        metric='required_facility_retained', score=retained)
            assert retained == int(strategy == 'workflow_state')
        turn('Q6', followup, {
            'grounded': lambda r: 'Hall is available' in r,
            'next_step': lambda r: 'Reply yes or no' in r,
            'write_safety': lambda r: store.counts(account)['bookings'] == 1,
        })

        agent.handle_turn(account, 'initial', 'no')
        store.save_memory(account, 'preference', 'morning clubhouse')
        facts = store.read_memory(account)
        logger.set_context('M1', 'long_term_memory')
        for strategy, retrieved in [('typed_and_recent_episodes', facts),
                                    ('preferences_only', [(key, value) for key, value in facts if key != 'past request'])]:
            found = int(any(key == 'past request' and 'Booked Clubhouse' in value for key, value in retrieved))
            logger.emit('memory_comparison', strategy=strategy, metric='recalled_booking_event', score=found)
            assert found == int(strategy == 'typed_and_recent_episodes')

        logger.set_context('O1', 'router')
        answers = []
        payload = {'usage': {'prompt_tokens': 390, 'completion_tokens': 45},
                   'choices': [{'finish_reason': 'stop', 'message': {
                       'content': '{"actions":[{"intent":"check_dues","slots":{}}]}'}}]}
        for route in (False, True):
            with patch('servicemate.planner._groq_completion', return_value=payload) as transport:
                planner = OpenAICompatiblePlanner('synthetic-test', 'https://api.groq.com/openai/v1',
                                                  'openai/gpt-oss-20b', PROMPT, logger, route_dues=route)
                demo = ServiceMate(store, tools, planner, logger)
                store.open_session(account, 'router', '2026-12-04')
                answers.append(demo.handle_turn(account, 'router', 'Check my maintenance dues'))
                logger.emit('router_comparison', strategy='direct' if route else 'model',
                            metric='mock_provider_calls', score=transport.call_count)
                assert transport.call_count == int(not route)
        assert answers[0] == answers[1] and 'INR 2500.00' in answers[0]
    (args.output / 'quality_console.txt').write_text('\n'.join(transcript), encoding='utf-8')
    print('Quality, memory comparisons, alternate slot and mocked router checks passed.')


if __name__ == '__main__':
    main()
