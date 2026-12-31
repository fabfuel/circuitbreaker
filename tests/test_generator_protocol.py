import pytest

from circuitbreaker import CircuitBreaker


@pytest.fixture(params=['direct', 'decorated', 'fallback'])
def generator_call(request):
    def make_call(source):
        breaker = CircuitBreaker(failure_threshold=1, fallback_function=source)

        if request.param == 'direct':
            return breaker, breaker.call_generator(source)

        if request.param == 'fallback':
            @breaker
            def unavailable():
                raise IOError('unavailable')
                yield

            with pytest.raises(IOError, match='unavailable'):
                next(unavailable())
            assert breaker.opened
            return breaker, unavailable()

        return breaker, breaker(source)()

    return make_call


def test_sync_generator_forwards_sent_values_and_return_value(generator_call):
    def source():
        received = yield 'ready'
        yield received
        return 'complete'

    breaker, stream = generator_call(source)
    was_open = breaker.opened
    assert next(stream) == 'ready'
    assert stream.send('ack') == 'ack'
    with pytest.raises(StopIteration) as stopped:
        next(stream)
    assert stopped.value.value == 'complete'
    assert breaker.opened == was_open


def test_sync_generator_forwards_thrown_exceptions(generator_call):
    def source():
        try:
            yield 'ready'
        except ValueError as exc:
            yield str(exc)
        return 'recovered'

    breaker, stream = generator_call(source)
    was_open = breaker.opened
    assert next(stream) == 'ready'
    assert stream.throw(ValueError('retry')) == 'retry'
    with pytest.raises(StopIteration) as stopped:
        next(stream)
    assert stopped.value.value == 'recovered'
    assert breaker.opened == was_open


def test_sync_generator_closes_underlying_generator(generator_call):
    events = []

    def source():
        try:
            yield 'ready'
        finally:
            events.append('closed')

    breaker, stream = generator_call(source)
    was_open = breaker.opened
    previous_failure = breaker.last_failure
    assert next(stream) == 'ready'
    stream.close()
    assert events == ['closed']
    assert breaker.opened == was_open
    assert breaker.failure_count == int(was_open)
    assert breaker.last_failure is previous_failure


def test_sync_generator_unhandled_throw_preserves_failure_accounting(generator_call):
    observed = []

    def source():
        try:
            yield 'ready'
        except ValueError as exc:
            observed.append(exc)
            raise

    breaker, stream = generator_call(source)
    was_open = breaker.opened
    previous_failure = breaker.last_failure
    failure = ValueError('unhandled')
    assert next(stream) == 'ready'
    with pytest.raises(ValueError, match='unhandled') as raised:
        stream.throw(failure)

    assert raised.value is failure
    assert observed == [failure]
    assert breaker.opened
    assert breaker.failure_count == 1
    assert breaker.last_failure is (previous_failure if was_open else failure)
