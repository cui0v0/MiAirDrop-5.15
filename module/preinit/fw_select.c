#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/utsname.h>
#include <unistd.h>

/* The build passes the device profile's values with -D; these are the defaults. */
#ifndef FW_PARAMETER
#define FW_PARAMETER "/sys/module/firmware_class/parameters/path"
#endif
#ifndef FW_PREFIX
#define FW_PREFIX "/data/adb/modules/miairdrop/firmware/"
#endif
#ifndef FW_KERNEL_PREFIX
#define FW_KERNEL_PREFIX "5.15."
#endif
#ifndef FW_STOCK_PATHS
#define FW_STOCK_PATHS "/odm/firmware:/odm/firmware/"
#endif
/* Fallback directories for firmware outside the module tree (for example BDF
 * files requested with request_firmware_direct, which never reaches ueventd).
 * argv[3] is a comma-separated list in the same format as firmware_class.path.
 */
#define FW_SEARCH_LIST_MAX 768

static int supported_kernel(const char *release)
{
    size_t prefix = strlen(FW_KERNEL_PREFIX);
    if (strncmp(release, FW_KERNEL_PREFIX, prefix))
        return 0;
    size_t patch = strspn(release + prefix, "0123456789");
    return patch && (!release[prefix + patch] || release[prefix + patch] == '-' || release[prefix + patch] == '+');
}

/* An empty parameter or one of the colon-separated stock values may be replaced. */
static int stock_path(const char *path)
{
    if (!path[0])
        return 1;
    for (const char *candidate = FW_STOCK_PATHS; *candidate;) {
        size_t length = strcspn(candidate, ":");
        if (strlen(path) == length && !strncmp(path, candidate, length))
            return 1;
        candidate += length;
        if (*candidate)
            candidate++;
    }
    return 0;
}

static int search_list_valid(const char *list)
{
    if (!list || strlen(list) > FW_SEARCH_LIST_MAX || strstr(list, ".."))
        return 0;
    if (!list[0])
        return 1;
    for (const char *p = list; *p; p++) {
        if (!((*p >= 'a' && *p <= 'z') || (*p >= 'A' && *p <= 'Z') ||
              (*p >= '0' && *p <= '9') || *p == '/' || *p == '.' || *p == '_' ||
              *p == '+' || *p == '-' || *p == ','))
            return 0;
        if (p == list || p[-1] == ',') {
            if (*p != '/')
                return 0;
        } else if (*p == ',') {
            /* Trailing comma would mean an empty entry. */
            if (!p[1])
                return 0;
        }
    }
    return 1;
}

static int build_target(const char *directory, const char *search_list, char *out, size_t capacity)
{
    if (!search_list[0])
        return (size_t)snprintf(out, capacity, "%s", directory) < capacity ? 0 : -1;
    return (size_t)snprintf(out, capacity, "%s,%s", directory, search_list) < capacity ? 0 : -1;
}

static int report(const char *state, const char *token, int result)
{
    printf("MIAIRDROP_FW_SELECT state=%s token=%s errno=%d\n", state, token, errno);
    fflush(stdout);
    return result;
}

static int read_text(int descriptor, char *buffer, size_t capacity)
{
    if (lseek(descriptor, 0, SEEK_SET) < 0)
        return -1;
    ssize_t count = read(descriptor, buffer, capacity - 1);
    if (count < 0 || count == (ssize_t)capacity - 1)
        return -1;
    buffer[count] = 0;
    while (count > 0 && (buffer[count - 1] == '\n' || buffer[count - 1] == '\r'))
        buffer[--count] = 0;
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 4)
        return report("BAD_ARGUMENTS", "none", 2);
    struct utsname kernel;
    if (uname(&kernel) || !supported_kernel(kernel.release))
        return report("UNSUPPORTED_KERNEL", "none", 2);
    const char *token = argv[1];
    const char *directory = argv[2];
    const char *search_list = argv[3];
    if (strlen(token) != 16 || strspn(token, "0123456789abcdef") != 16)
        return report("BAD_TOKEN", "none", 2);
    if (!search_list_valid(search_list))
        return report("BAD_SEARCH_PATHS", token, 2);
    char expected[256];
    char target[1024];
    if (snprintf(expected, sizeof(expected), "%s%s", FW_PREFIX, token) >= (int)sizeof(expected) ||
        strcmp(expected, directory))
        return report("BAD_DIRECTORY", token, 2);
    if (build_target(directory, search_list, target, sizeof(target)))
        return report("BAD_SEARCH_PATHS", token, 2);
    int parameter = open(FW_PARAMETER, O_RDWR | O_NOFOLLOW | O_CLOEXEC);
    char current[1024];
    if (parameter < 0 || read_text(parameter, current, sizeof(current)))
        return report("PARAMETER_READ_FAILED", token, 4);
    if (!strcmp(current, target)) {
        errno = 0;
        return report("ALREADY_SELECTED", token, 0);
    }
    /* Replace an empty value, a stock value, or our module directory with stale extras. */
    char current_first[256];
    size_t first_len = strcspn(current, ",");
    if (first_len >= sizeof(current_first))
        first_len = sizeof(current_first) - 1;
    memcpy(current_first, current, first_len);
    current_first[first_len] = '\0';
    int accepted = stock_path(current) ||
                   (strlen(current_first) < sizeof(expected) &&
                    !strncmp(current_first, FW_PREFIX, strlen(FW_PREFIX)));
    if (!accepted)
        return report("PARAMETER_NOT_STOCK", token, 4);
    size_t length = strlen(target);
    if (lseek(parameter, 0, SEEK_SET) < 0 || write(parameter, target, length) != (ssize_t)length ||
        read_text(parameter, current, sizeof(current)) || strcmp(current, target))
        return report("PARAMETER_WRITE_FAILED", token, 6);
    errno = 0;
    return report("SELECTED", token, 0);
}
