// wit-bindgen generates extension.h from Zed's extension interface.
#include "extension.h"

#include <stdlib.h>
#include <string.h>

typedef extension_string_t String;
typedef extension_borrow_worktree_t Worktree;
typedef extension_option_string_t OptionalString;
typedef extension_start_debugging_request_arguments_request_t RequestKind;

static const RequestKind launch = ZED_EXTENSION_DAP_START_DEBUGGING_REQUEST_ARGUMENTS_REQUEST_LAUNCH;

static bool fail(String *error, const char *message) {
    extension_string_dup(error, message);
    return false;
}

// Input strings are ours. The generated bindings release the worktree borrow
// and free returned strings once Zed has read them.
static String take(String *source) {
    String result = *source;
    *source = (String){0};
    return result;
}

static bool command(Worktree tree, String *path, const char *subcommand, String *exe,
                    extension_list_string_t *args, String *error) {
    if (path && path->len) {
        *exe = take(path);
    } else {
        String name;
        extension_string_set(&name, "qq");
        if (!extension_method_worktree_which(tree, &name, exe)) {
            return fail(error, "Install qq and add it to PATH.");
        }
    }
    args->ptr = malloc(sizeof *args->ptr);
    if (!args->ptr) {
        extension_string_free(exe);
        return fail(error, "Could not allocate the qq command.");
    }
    extension_string_dup(args->ptr, subcommand);
    args->len = 1;
    return true;
}

void exports_extension_init_extension(void) {}

bool exports_extension_language_server_command(String *id, Worktree tree, extension_command_t *out, String *error) {
    extension_string_free(id);
    *out = (extension_command_t){0};
    return command(tree, NULL, "lsp", &out->command, &out->args, error);
}

bool exports_extension_get_dap_binary(String *id, extension_debug_task_definition_t *task, String *path,
                                      Worktree tree, extension_debug_adapter_binary_t *out, String *error) {
    *out = (extension_debug_adapter_binary_t){0};
    bool ok = task->tcp_connection.is_some
        ? fail(error, "qq dap uses standard input and output.")
        : command(tree, path, "dap", &out->command.val, &out->arguments, error);
    if (ok) {
        out->command.is_some = true;
        out->request_args.request = launch;
        out->request_args.configuration = take(&task->config);
    }
    extension_string_free(id);
    if (path) extension_string_free(path);
    extension_debug_task_definition_free(task);
    return ok;
}

bool exports_extension_dap_request_kind(String *id, String *config, RequestKind *out, String *) {
    extension_string_free(id);
    extension_string_free(config);
    *out = launch;
    return true;
}

// The launch dialog supplies UTF-8 fields. Count the JSON bytes before
// allocating once. A debug.json launch already has JSON and skips this step.
typedef struct {
    uint8_t *ptr;
    size_t len, capacity;
} Json;

static bool append(Json *json, const void *bytes, size_t len) {
    if (len > json->capacity - json->len) return false;
    if (json->ptr) memcpy(json->ptr + json->len, bytes, len);
    json->len += len;
    return true;
}

static bool literal(Json *json, const char *text) {
    return append(json, text, strlen(text));
}

static bool quoted(Json *json, String text) {
    static const char hex[] = "0123456789abcdef";
    if (!literal(json, "\"")) return false;
    for (size_t i = 0; i < text.len; ++i) {
        uint8_t c = text.ptr[i];
        if (c < 32) {
            char escape[] = {'\\', 'u', '0', '0', hex[c >> 4], hex[c & 15]};
            if (!append(json, escape, sizeof escape)) return false;
        } else {
            if ((c == '"' || c == '\\') && !literal(json, "\\")) return false;
            if (!append(json, &c, 1)) return false;
        }
    }
    return literal(json, "\"");
}

static bool encode(Json *json, const extension_debug_config_t *config) {
    const extension_launch_request_t *req = &config->request.val.launch;
    if (!literal(json, "{\"request\":\"launch\",\"program\":") || !quoted(json, req->program)) return false;
    if (req->cwd.is_some && !(literal(json, ",\"cwd\":") && quoted(json, req->cwd.val))) return false;
    if (req->args.len) {
        if (!literal(json, ",\"args\":[")) return false;
        for (size_t i = 0; i < req->args.len; ++i) {
            if (i && !literal(json, ",")) return false;
            if (!quoted(json, req->args.ptr[i])) return false;
        }
        if (!literal(json, "]")) return false;
    }
    if (config->stop_on_entry.is_some) {
        if (!literal(json, ",\"stopOnEntry\":") || !literal(json, config->stop_on_entry.val ? "true" : "false")) {
            return false;
        }
    }
    return literal(json, "}");
}

static bool scenario(extension_debug_config_t *config, extension_debug_scenario_t *out, String *error) {
    if (config->request.tag != ZED_EXTENSION_DAP_DEBUG_REQUEST_LAUNCH) {
        return fail(error, "qq dap can launch a qq file. Attaching to a process is unsupported.");
    }
    const extension_launch_request_t *req = &config->request.val.launch;
    if (!req->program.len) return fail(error, "Choose a .qq file to debug.");
    if (req->envs.len) return fail(error, "qq dap does not accept environment overrides.");
    Json count = {.capacity = SIZE_MAX};
    if (!encode(&count, config)) return fail(error, "The qq launch configuration is too large.");
    Json json = {.ptr = malloc(count.len), .capacity = count.len};
    if (!json.ptr || !encode(&json, config)) {
        free(json.ptr);
        return fail(error, "Could not build the qq launch configuration.");
    }
    *out = (extension_debug_scenario_t){
        .label = take(&config->label),
        .adapter = take(&config->adapter),
        .config = {json.ptr, json.len},
    };
    return true;
}

bool exports_extension_dap_config_to_scenario(extension_debug_config_t *config, extension_debug_scenario_t *out,
                                              String *error) {
    bool ok = scenario(config, out, error);
    extension_debug_config_free(config);
    return ok;
}

// Zed requires every interface export, even for features the manifest omits.
bool exports_extension_language_server_initialization_options(String *id, Worktree, OptionalString *out, String *) {
    extension_string_free(id);
    *out = (OptionalString){0};
    return true;
}

bool exports_extension_language_server_workspace_configuration(String *id, Worktree tree, OptionalString *out,
                                                               String *error) {
    return exports_extension_language_server_initialization_options(id, tree, out, error);
}

bool exports_extension_language_server_additional_initialization_options(String *id, String *target, Worktree tree,
                                                                         OptionalString *out, String *error) {
    extension_string_free(target);
    return exports_extension_language_server_initialization_options(id, tree, out, error);
}

bool exports_extension_language_server_additional_workspace_configuration(String *id, String *target, Worktree tree,
                                                                          OptionalString *out, String *error) {
    return exports_extension_language_server_additional_initialization_options(id, target, tree, out, error);
}

bool exports_extension_labels_for_completions(String *id, extension_list_completion_t *items,
                                              extension_list_option_code_label_t *out, String *) {
    extension_string_free(id);
    extension_list_completion_free(items);
    *out = (extension_list_option_code_label_t){0};
    return true;
}

bool exports_extension_labels_for_symbols(String *id, extension_list_symbol_t *items,
                                          extension_list_option_code_label_t *out, String *) {
    extension_string_free(id);
    extension_list_symbol_free(items);
    *out = (extension_list_option_code_label_t){0};
    return true;
}

bool exports_extension_complete_slash_command_argument(extension_slash_command_t *cmd, extension_list_string_t *args,
    extension_list_slash_command_argument_completion_t *out, String *) {
    extension_slash_command_free(cmd);
    extension_list_string_free(args);
    *out = (extension_list_slash_command_argument_completion_t){0};
    return true;
}

bool exports_extension_run_slash_command(extension_slash_command_t *cmd, extension_list_string_t *args, Worktree *,
                                         extension_slash_command_output_t *, String *error) {
    extension_slash_command_free(cmd);
    extension_list_string_free(args);
    return fail(error, "qq does not provide slash commands.");
}

bool exports_extension_context_server_command(String *id, extension_borrow_project_t, extension_command_t *,
                                              String *error) {
    extension_string_free(id);
    return fail(error, "qq does not provide a context server.");
}

bool exports_extension_context_server_configuration(String *id, extension_borrow_project_t,
    extension_option_context_server_configuration_t *out, String *) {
    extension_string_free(id);
    *out = (extension_option_context_server_configuration_t){0};
    return true;
}

bool exports_extension_suggest_docs_packages(String *id, extension_list_string_t *out, String *) {
    extension_string_free(id);
    *out = (extension_list_string_t){0};
    return true;
}

bool exports_extension_index_docs(String *id, String *name, extension_borrow_key_value_store_t, String *error) {
    extension_string_free(id);
    extension_string_free(name);
    return fail(error, "Use qq doc to generate documentation.");
}

bool exports_extension_dap_locator_create_scenario(String *id, extension_build_task_template_t *task, String *label,
                                                    String *adapter, extension_debug_scenario_t *) {
    extension_string_free(id);
    extension_build_task_template_free(task);
    extension_string_free(label);
    extension_string_free(adapter);
    return false;
}

bool exports_extension_run_dap_locator(String *id, extension_resolved_task_t *task, extension_debug_request_t *,
                                       String *error) {
    extension_string_free(id);
    extension_resolved_task_free(task);
    return fail(error, "Choose a .qq file to debug.");
}
