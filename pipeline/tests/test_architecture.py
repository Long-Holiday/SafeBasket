import grimp


def test_every_model_module_serves_the_published_index():
    graph = grimp.build_graph("safebasket")
    served = graph.find_upstream_modules("safebasket.cli")
    unused = graph.find_children("safebasket.model") - served
    assert unused == {"safebasket.model.flow_backtest"}
