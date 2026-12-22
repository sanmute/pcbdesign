import pytest
import numpy as np

from pcb_place.anneal import anneal
from pcb_place.objective import Objective, State, evaluate, hpwl_of


def test_objective_decreases_or_stays_equal(small_board, config):
    result = anneal(small_board, config, log=lambda s: None)
    assert result.best_terms.total <= result.initial_terms.total
    assert result.best_terms.total < result.initial_terms.total, "scattered board should improve"
    assert result.best_terms.hpwl < result.initial_terms.hpwl
    assert result.best_terms.overlap == 0.0
    fresh = evaluate(small_board, config, result.best)
    assert np.isclose(fresh.total, result.best_terms.total)


def test_overlapping_courtyards_are_penalised(small_board, config):
    state = State.from_board(small_board)
    state.x[1], state.y[1] = state.x[0] + 0.5, state.y[0]
    state.x[5] = 30.0  # keep U1/Q1 apart so R1/R2 is the only overlap
    terms = evaluate(small_board, config, state)
    assert terms.overlap > 0
    penalty = terms.total - config["weights"]["hpwl"] * terms.hpwl
    assert penalty > 0
    assert penalty == pytest.approx(config["weights"]["overlap"] * terms.overlap)


def test_no_overlap_means_no_overlap_penalty(small_board, config):
    state = State.from_board(small_board)
    state.x[5] = 30.0  # separate U1 and Q1, the only overlapping pair
    assert evaluate(small_board, config, state).overlap == 0.0


def test_outside_outline_is_penalised(small_board, config):
    state = State.from_board(small_board)
    state.x[0] = -5.0
    assert evaluate(small_board, config, state).outside > 0


def test_hot_parts_closer_than_minimum_are_penalised(small_board, config):
    state = State.from_board(small_board)
    state.x[5], state.y[5] = state.x[4] + 6.0, state.y[4]  # courtyard gap 2 mm < 5 mm
    assert evaluate(small_board, config, state).thermal > 0
    state.x[5] = state.x[4] + 10.0  # gap 6 mm
    assert evaluate(small_board, config, state).thermal == 0.0


def test_incremental_update_matches_full_evaluation(small_board, config):
    rng = np.random.default_rng(1)
    state = State.from_board(small_board)
    obj = Objective(small_board, config)
    obj.full(state)
    for _ in range(500):
        idx = [int(i) for i in rng.choice(6, size=int(rng.integers(1, 3)), replace=False)]
        old = state.copy()
        for i in idx:
            state.x[i] += rng.normal(0, 4)
            state.y[i] += rng.normal(0, 4)
            state.rot[i] = (state.rot[i] + 90 * int(rng.integers(4))) % 360
        _, undo = obj.update(state, idx)
        if rng.random() < 0.5:
            undo()
            state = old
        assert np.isclose(obj.terms().total, evaluate(small_board, config, state).total)
    assert np.isclose(obj.terms().hpwl, hpwl_of(small_board, state))
