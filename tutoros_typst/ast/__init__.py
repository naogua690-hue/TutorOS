"""Public render AST types and adapters."""
if __name__ == "ast":
    # When launched from tutoros_typst/, stdlib inspect must still import stdlib ast.
    from importlib.machinery import PathFinder
    from importlib.util import module_from_spec
    import sys
    import sysconfig

    spec = PathFinder.find_spec("ast", [sysconfig.get_path("stdlib")])
    module = module_from_spec(spec)
    sys.modules["ast"] = module
    spec.loader.exec_module(module)
else:
    from .adapters import ASTAdapter, LegacyWordPdfASTAdapter
    from .schema import DocumentHeader, QuestionBlock, RenderProfile, SectionBlock, UniversalRenderAST

    __all__ = [
        "ASTAdapter", "LegacyWordPdfASTAdapter", "DocumentHeader", "QuestionBlock",
        "RenderProfile", "SectionBlock", "UniversalRenderAST",
    ]
