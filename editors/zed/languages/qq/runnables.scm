((function_declaration !receiver name: (identifier) @run)
  (#eq? @run "main")
  (#set! tag qq-run))

((test_declaration "test" @run)
  (#set! tag qq-test))
