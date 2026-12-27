(function_declaration body: (_) @function.inner) @function.outer
(test_declaration (block) @function.inner) @function.outer
(lambda_expression) @function.outer
(lambda_expression ["||" ("|" "|")] [(_) @function.inner ";"]+)
[(struct_declaration) (enum_declaration) (interface_declaration)] @class.outer
[(fields) (inline_fields) (variants) (method_signature)] @class.inner
[(for_statement) (while_statement)] @loop.outer
(loop_block) @loop.inner
[(if_expression) (match_expression)] @conditional.outer
(if_expression (block) @conditional.inner)
(elif_clause (block) @conditional.inner)
(else_clause (block) @conditional.inner)
(match_arm) @conditional.inner
(call_expression (arguments) @call.inner) @call.outer
[(parameter) (argument)] @parameter.outer
(parameter name: (_) @parameter.inner)
(argument value: (_) @parameter.inner)
[(block) (loop_block) (match_colon_block) (match_arrow_block)] @block.outer
(block [(_) @block.inner ";"]+)
(loop_block [(_) @block.inner ";"]+)
(match_colon_block [(_) @block.inner ";"]+)
(match_arrow_block [(_) @block.inner ";"]+)
(comment) @comment.outer
