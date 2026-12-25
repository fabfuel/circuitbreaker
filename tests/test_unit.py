import warnings
from inspect import iscoroutinefunction, isgeneratorfunction, isasyncgenfunction

import pytest

from circuitbreaker import CircuitBreaker, CircuitBreakerError, CircuitBreakerMonitor, circuit


@pytest.fixture
def resolve_circuitbreaker_call_method(function_type):
    def cb_call(circuit_breaker):
        mapping = {
            "sync-function": circuit_breaker.call,
            "sync-generator": circuit_breaker.call_generator,
            "async-function": circuit_breaker.call_async,
            "async-generator": circuit_breaker.call_async_generator,
        }
        return mapping[function_type]

    return cb_call


class FooError(Exception):
    def __init__(self, val=None):
        self.val = val


class BarError(Exception):
    pass


def test_circuitbreaker__str__():
    cb = CircuitBreaker(name='Foobar')
    assert str(cb) == 'Foobar'


def test_circuitbreaker_unnamed__str__():
    cb = CircuitBreaker()
    assert str(cb) == 'unnamed_CircuitBreaker'


def test_circuitbreaker_error__str__():
    cb = CircuitBreaker(name='Foobar')
    cb._last_failure = Exception()
    error = CircuitBreakerError(cb)

    assert str(error).startswith('Circuit "Foobar" OPEN until ')
    assert str(error).endswith('(0 failures, 30 sec remaining) (last_failure: Exception())')


def test_circuitbreaker_error_exposes_breaker_and_last_failure():
    cb = CircuitBreaker(name='Foobar')
    failure = ValueError('boom')
    cb._last_failure = failure
    error = CircuitBreakerError(cb)

    assert error.circuit_breaker is cb
    assert error.last_failure is failure


def test_circuitbreaker_decorate_does_not_warn_about_coroutine_detection():
    # `asyncio.iscoroutinefunction` is deprecated since Python 3.14 and scheduled for
    # removal in 3.16, where importing it fails outright. Decorating must not use it.
    def sync_target():
        pass

    async def async_target():
        pass

    with warnings.catch_warnings():
        warnings.simplefilter('error', DeprecationWarning)
        CircuitBreaker(name='Foobar').decorate(sync_target)
        CircuitBreaker(name='Barbaz').decorate(async_target)


async def test_circuitbreaker_wrapper_matches_function_type(function, is_async, is_generator):
    cb = CircuitBreaker(name='Foobar')
    wrapper = cb(function)

    assert (
        isgeneratorfunction(function) == isgeneratorfunction(wrapper)
        == (not is_async and is_generator)
    )
    assert (
        iscoroutinefunction(function) == iscoroutinefunction(wrapper)
        == (is_async and not is_generator)
    )
    assert (
        isasyncgenfunction(function) == isasyncgenfunction(wrapper)
        == (is_async and is_generator)
    )


async def test_circuitbreaker_should_save_last_exception_on_failure_call(
    resolve_call, resolve_circuitbreaker_call_method, function, function_call_error
):
    cb = CircuitBreaker(name='Foobar')

    cb_call = resolve_circuitbreaker_call_method(cb)
    with pytest.raises(function_call_error):
        await resolve_call(cb_call(function))

    assert isinstance(cb.last_failure, function_call_error)


async def test_circuitbreaker_should_clear_last_exception_on_success_call(
    resolve_call, resolve_circuitbreaker_call_method, function
):
    cb = CircuitBreaker(name='Foobar')
    cb._last_failure = IOError()
    assert isinstance(cb.last_failure, IOError)

    cb_call = resolve_circuitbreaker_call_method(cb)
    await resolve_call(cb_call(function))

    assert cb.last_failure is None


async def test_circuitbreaker_should_call_fallback_function_if_open(
    resolve_call, function, fallback_function, mock_fallback_call, fallback_call_return_value, monkeypatch
):
    monkeypatch.setattr(CircuitBreaker, 'opened', property(lambda self: True))

    cb = CircuitBreaker(name='WithFallback', fallback_function=fallback_function)
    decorated_func = cb.decorate(function)

    assert await resolve_call(decorated_func()) == fallback_call_return_value
    mock_fallback_call.assert_called_once_with()


async def test_circuitbreaker_should_not_call_function_if_open(
    resolve_call, function, mock_function_call, fallback_function, fallback_call_return_value, monkeypatch
):
    monkeypatch.setattr(CircuitBreaker, 'opened', property(lambda self: True))

    cb = CircuitBreaker(name='WithFallback', fallback_function=fallback_function)
    decorated_func = cb.decorate(function)

    assert await resolve_call(decorated_func()) == fallback_call_return_value
    assert not mock_function_call.called


async def test_circuitbreaker_call_fallback_function_with_parameters(
    resolve_call, function, fallback_function, mock_fallback_call, fallback_call_return_value, monkeypatch
):
    # mock opened prop to see if fallback is called with correct parameters.
    monkeypatch.setattr(CircuitBreaker, 'opened', property(lambda self: True))

    cb = CircuitBreaker(name='WithFallback', fallback_function=fallback_function)
    decorated_func = cb.decorate(function)

    assert await resolve_call(decorated_func('test2', test='test')) == fallback_call_return_value

    # check args and kwargs are getting correctly to fallback function
    mock_fallback_call.assert_called_once_with('test2', test='test')


def test_circuit_decorator_without_args(mocker, function):
    decorate_patch = mocker.patch.object(CircuitBreaker, 'decorate')
    circuit(function)
    decorate_patch.assert_called_once_with(function)


def test_circuit_decorator_with_args():
    def function_fallback():
        return True

    breaker = circuit(10, 20, KeyError, 'foobar', function_fallback)

    assert breaker.is_failure(KeyError, None)
    assert not breaker.is_failure(Exception, None)
    assert not breaker.is_failure(FooError, None)
    assert breaker._failure_threshold == 10
    assert breaker._recovery_timeout == 20
    assert breaker._name == "foobar"
    assert breaker._fallback_function == function_fallback


def test_breaker_expected_exception_is_predicate():
    def is_four_foo(thrown_type, thrown_value):
        return thrown_value.val == 4

    breaker_four = circuit(expected_exception=is_four_foo)

    assert breaker_four.is_failure(FooError, FooError(4))
    assert not breaker_four.is_failure(FooError, FooError(2))


def test_breaker_default_constructor_traps_Exception():
    breaker = circuit()
    assert breaker.is_failure(Exception, Exception())
    assert breaker.is_failure(FooError, FooError())


def test_breaker_expected_exception_is_custom_exception():
    breaker = circuit(expected_exception=FooError)
    assert breaker.is_failure(FooError, FooError())
    assert not breaker.is_failure(Exception, Exception())


def test_breaker_constructor_expected_exception_is_exception_list():
    breaker = circuit(expected_exception=(FooError, BarError))
    assert breaker.is_failure(FooError, FooError())
    assert breaker.is_failure(BarError, BarError())
    assert not breaker.is_failure(Exception, Exception())


def test_constructor_mistake_name_bytes():
    with pytest.raises(ValueError, match="expected_exception cannot be a string *"):
        circuit(10, 20, b"foobar")


def test_constructor_mistake_name_unicode():
    with pytest.raises(ValueError, match="expected_exception cannot be a string *"):
        circuit(10, 20, u"foobar")


def test_constructor_mistake_expected_exception():
    class Widget:
        pass

    with pytest.raises(ValueError, match="expected_exception does not look like a predicate*"):
        circuit(10, 20, expected_exception=Widget)


def test_advanced_usage_circuitbreaker_subclass():
    class MyCircuitBreaker(CircuitBreaker):
        EXPECTED_EXCEPTION = FooError

    mybreaker = circuit(cls=MyCircuitBreaker)
    assert not mybreaker.is_failure(Exception, Exception())
    assert mybreaker.is_failure(FooError, FooError())


def test_advanced_usage_circuitbreaker_subclass_with_list():
    class MyCircuitBreaker(CircuitBreaker):
        EXPECTED_EXCEPTION = (FooError, BarError)

    mybreaker = circuit(cls=MyCircuitBreaker)
    assert not mybreaker.is_failure(Exception, Exception())
    assert mybreaker.is_failure(FooError, FooError())
    assert mybreaker.is_failure(BarError, BarError())


def test_advanced_usage_circuitbreaker_subclass_with_predicate():
    def is_foo_4(thrown_type, thrown_value):
        return issubclass(thrown_type, FooError) and thrown_value.val == 4

    class FooFourBreaker(CircuitBreaker):
        EXPECTED_EXCEPTION = is_foo_4

    breaker = circuit(cls=FooFourBreaker)
    assert not breaker.is_failure(Exception, Exception())
    assert not breaker.is_failure(FooError, FooError())
    assert breaker.is_failure(FooError, FooError(4))


def test_advanced_usage_circuitbreaker_default_expected_exception():
    class NervousBreaker(CircuitBreaker):
        FAILURE_THRESHOLD = 1

    breaker = circuit(cls=NervousBreaker)
    assert breaker._failure_threshold == 1
    assert breaker.is_failure(Exception, Exception())


def test_advanced_usage_circuitbreaker_inherited_expected_exception():
    class BaseBreaker(CircuitBreaker):
        EXPECTED_EXCEPTION = FooError

    class ChildBreaker(BaseBreaker):
        FAILURE_THRESHOLD = 1

    breaker = circuit(cls=ChildBreaker)
    assert breaker._failure_threshold == 1
    assert breaker.is_failure(FooError, FooError())
    assert not breaker.is_failure(BarError, BarError())
    assert not breaker.is_failure(Exception, Exception())

    # End-to-end: unexpected exception must not trip the inherited breaker
    with pytest.raises(BarError):
        breaker.call(lambda: (_ for _ in ()).throw(BarError()))
    assert breaker.closed
    assert breaker.failure_count == 0

    with pytest.raises(FooError):
        breaker.call(lambda: (_ for _ in ()).throw(FooError()))
    assert breaker.opened
    assert breaker.failure_count == 1


def test_advanced_usage_circuitbreaker_inherited_expected_exception_predicate():
    def is_foo_4(thrown_type, thrown_value):
        return issubclass(thrown_type, FooError) and thrown_value.val == 4

    class BasePredicateBreaker(CircuitBreaker):
        EXPECTED_EXCEPTION = is_foo_4

    class ChildPredicateBreaker(BasePredicateBreaker):
        FAILURE_THRESHOLD = 2

    breaker = circuit(cls=ChildPredicateBreaker)
    assert not breaker.is_failure(Exception, Exception())
    assert not breaker.is_failure(FooError, FooError(2))
    assert breaker.is_failure(FooError, FooError(4))


def test_advanced_usage_circuitbreaker_inherited_expected_exception_precedence():
    class ExceptionMixin:
        EXPECTED_EXCEPTION = (FooError, BarError)

    class MixedBreaker(ExceptionMixin, CircuitBreaker):
        pass

    class OverrideBreaker(MixedBreaker):
        EXPECTED_EXCEPTION = FooError

    mixed = MixedBreaker()
    assert mixed.is_failure(FooError, FooError())
    assert mixed.is_failure(BarError, BarError())
    assert not mixed.is_failure(Exception, Exception())

    overridden = OverrideBreaker()
    assert overridden.is_failure(FooError, FooError())
    assert not overridden.is_failure(BarError, BarError())

    explicit = MixedBreaker(expected_exception=BarError)
    assert not explicit.is_failure(FooError, FooError())
    assert explicit.is_failure(BarError, BarError())


def function_in_module(module):
    def func():
        pass

    func.__module__ = module
    return func


def test_monitor_keeps_circuits_with_same_name_from_different_modules():
    breaker_a = CircuitBreaker()
    breaker_a(function_in_module('example_a'))
    breaker_b = CircuitBreaker()
    breaker_b(function_in_module('example_b'))

    assert breaker_a.name == breaker_b.name
    assert CircuitBreakerMonitor.get(breaker_a.name) is breaker_b
    assert CircuitBreakerMonitor.get('example_a.' + breaker_a.name) is breaker_a
    assert CircuitBreakerMonitor.get('example_b.' + breaker_b.name) is breaker_b
    assert CircuitBreakerMonitor.get_circuits() == [breaker_a, breaker_b]


def test_monitor_includes_shadowed_circuit_in_open_circuits():
    breaker_a = CircuitBreaker(failure_threshold=1)
    breaker_a(function_in_module('example_a'))
    CircuitBreaker()(function_in_module('example_b'))

    breaker_a._CircuitBreaker__call_failed()

    assert list(CircuitBreakerMonitor.get_open()) == [breaker_a]
    assert CircuitBreakerMonitor.all_closed() is False


def test_monitor_lists_circuit_decorating_several_modules_once():
    breaker = CircuitBreaker(name='shared')
    breaker(function_in_module('example_a'))
    breaker(function_in_module('example_b'))

    assert CircuitBreakerMonitor.get('shared') is breaker
    assert CircuitBreakerMonitor.get('example_a.shared') is breaker
    assert CircuitBreakerMonitor.get('example_b.shared') is breaker
    assert CircuitBreakerMonitor.get_circuits() == [breaker]


def test_monitor_register_without_module():
    breaker = CircuitBreaker(name='manual')
    CircuitBreakerMonitor.register(breaker)

    assert CircuitBreakerMonitor.get('manual') is breaker
    assert CircuitBreakerMonitor.get_circuits() == [breaker]


def test_monitor_clear():
    circuit(function_in_module('example_a'))

    CircuitBreakerMonitor.clear()

    assert CircuitBreakerMonitor.get_circuits() == []
    assert CircuitBreakerMonitor.circuit_breakers == {}
    assert CircuitBreakerMonitor.qualified_circuit_breakers == {}
