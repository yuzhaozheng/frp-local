/* 仅用于自动化测试的假 frpc：解析 -c 配置里的 log.to，写入成功日志后常驻。 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static void write_ts(FILE *log) {
    time_t now = time(NULL);
    struct tm *tmv = localtime(&now);
    char buf[32];
    strftime(buf, sizeof(buf), "%Y-%m-%d %H:%M:%S", tmv);
    fprintf(log, "%s.000 ", buf);
}

int main(int argc, char **argv) {
    const char *config = NULL;
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], "-c") == 0 || strcmp(argv[i], "--config") == 0) {
            config = argv[i + 1];
        }
    }
    if (!config) return 2;
    FILE *fp = fopen(config, "r");
    if (!fp) return 3;
    char log_path[1024] = "";
    char proxy_name[256] = "";
    int immediate_fail = 0;
    char line[2048];
    while (fgets(line, sizeof(line), fp)) {
        char *p = strstr(line, "log.to");
        if (p) {
            char *q = strchr(p, '"');
            if (q) {
                q++;
                char *end = strchr(q, '"');
                if (end) {
                    size_t n = (size_t)(end - q);
                    if (n >= sizeof(log_path)) n = sizeof(log_path) - 1;
                    memcpy(log_path, q, n);
                    log_path[n] = '\0';
                }
            }
        }
        char *n = strstr(line, "name = \"");
        if (n && !proxy_name[0]) {
            n += 8;
            char *end = strchr(n, '"');
            if (end) {
                size_t len = (size_t)(end - n);
                if (len >= sizeof(proxy_name)) len = sizeof(proxy_name) - 1;
                memcpy(proxy_name, n, len);
                proxy_name[len] = '\0';
            }
        }
    }
    fclose(fp);
    if (strstr(proxy_name, "bad-immediate")) immediate_fail = 1;
    if (log_path[0]) {
        FILE *log = fopen(log_path, "a");
        if (log) {
            if (immediate_fail) {
                write_ts(log);
                fprintf(log, "[E] login to server failed: test error\n");
            } else {
                write_ts(log);
                fprintf(log, "[I] login to server success, get run id [test]\n");
                write_ts(log);
                fprintf(log, "[I] [%s] start proxy success\n", proxy_name);
            }
            fflush(log);
            fclose(log);
        }
    }
    if (immediate_fail) return 1;
    for (;;) sleep(60);
    return 0;
}
