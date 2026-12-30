use crate::common::compile_src;
use qq::backend::c11;

#[test]
fn c11_binary_stdio_is_executable_only() {
    let read_src = "main() int uses io:\n data byte[1]\n trust { read_fd(0, &data[0], 1) }\n";
    let write_src = "main() int uses io:\n data byte[1]\n data[0]='x'\n trust { write_fd(1, &data[0], 1) }\n";
    let numeric_src = "main() uses io:\n print_f(-0.5)\n";
    let fallible_src = "main()!oops:\n fail oops\n";
    let quiet_src = "main() int:\n 0\n";
    for (src, input, output) in [
        (read_src, true, false), (write_src, false, true), (numeric_src, false, true),
        (fallible_src, false, true), (quiet_src, false, false),
    ] {
        let (_, _, mir) = compile_src(src).unwrap();
        let unit = c11::emit_c(&mir, None, false);
        let helper = "void qq_enable_binary_stream(";
        assert!(!unit.contains(helper));
        let entry = mir.main_fn.unwrap();
        let app = c11::emit_c(&mir, Some(entry), false);
        assert_eq!(app.contains(helper), input || output);
        if let Some(h) = app.find(helper) {
            assert!(h < app.find(" qq_f0(").unwrap());
        }
        let stdin = "qq_enable_binary_stdin();";
        let setup_output = "qq_enable_binary_output();";
        let main = &app[app.find("int main(").unwrap()..];
        assert_eq!(main.contains(stdin), input);
        assert_eq!(main.contains(setup_output), output);
        for report in [c11::emit_c(&mir, Some(entry), true), c11::emit_test_driver_c(&mir, &[entry])] {
            assert_eq!(report.contains(helper), input);
            assert_eq!(report.contains(stdin), input);
            assert!(!report.contains(setup_output));
            assert!(report.contains("_setmode(_fileno(stdout), _O_BINARY)"));
        }
    }
}
