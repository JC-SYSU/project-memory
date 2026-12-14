// Started by the selected terminal, never by the disk-authorized reader.
// posix_spawn reports exec failures synchronously; a terminal PID isn't a CLI receipt.
#include <spawn.h>
#include <fcntl.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
extern char **environ;
int main(int argc, char **argv) {
    if (argc < 4) return 64;
    // Claim the launch before starting it. A delayed or duplicate open cannot
    // start another client after the request has been withdrawn or claimed.
    if (unlink(argv[1]) != 0) return 75;
    int fd = open("receipt.pending", O_CREAT|O_EXCL|O_WRONLY|O_CLOEXEC, 0600);
    if (fd < 0) return 74;
    int dirfd = open(".", O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    int error = dirfd < 0 || chdir(argv[2]) != 0 ? errno : 0;
    pid_t child = 0;
    if (!error) error = posix_spawn(&child, argv[3], NULL, NULL, &argv[3], environ);
    dprintf(fd, "%d\n", error); close(fd);
    if (dirfd >= 0) { renameat(dirfd,"receipt.pending",dirfd,"receipt"); close(dirfd); }
    if (error) { fprintf(stderr,"无法启动客户端：%s\n",strerror(error)); return 1; }
    int status = 0;
    while (waitpid(child,&status,0)<0) if(errno!=EINTR) return 1;
    if (WIFEXITED(status) && WEXITSTATUS(status)==0) return 0;
    int code=WIFEXITED(status)?WEXITSTATUS(status):128+WTERMSIG(status);
    fprintf(stderr,"客户端已退出（状态 %d）；未切换客户端或创建替代会话。\n",code);
    return code;
}
