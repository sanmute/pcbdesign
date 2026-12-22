import numpy as np

from pcb_place.anneal import anneal


def test_same_seed_same_output(small_board, config):
    a = anneal(small_board, config, log=lambda s: None)
    b = anneal(small_board, config, log=lambda s: None)
    assert np.array_equal(a.best.x, b.best.x)
    assert np.array_equal(a.best.y, b.best.y)
    assert np.array_equal(a.best.rot, b.best.rot)
    assert a.accepted == b.accepted
    assert a.history == b.history


def test_different_seed_explores_differently(small_board, config):
    a = anneal(small_board, config, log=lambda s: None)
    config["seed"] = 8
    b = anneal(small_board, config, log=lambda s: None)
    assert a.history != b.history


def test_fixed_parts_do_not_move(small_board, config):
    config["fixed_parts"] = []
    small_board.parts[0].fixed = True
    result = anneal(small_board, config, log=lambda s: None)
    assert (result.best.x[0], result.best.y[0], result.best.rot[0]) == (3.0, 3.0, 0.0)


def test_logs_every_500_iterations(small_board, config):
    lines = []
    anneal(small_board, config, log=lines.append)
    iters = [int(l.split()[1]) for l in lines if l.startswith("iter")]
    assert iters == list(range(500, 4001, 500))


def test_stops_when_objective_stalls(small_board, config):
    config["anneal"].update(max_iterations=50000, stall_iterations=300)
    result = anneal(small_board, config, log=lambda s: None)
    assert result.iterations < 50000
    assert "unchanged for 300" in result.stop_reason
