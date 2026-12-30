#ifndef _WIN32
#include <sys/ioctl.h>

static int qq_signal_accept_one(int listener) {
#if defined(__linux__) || defined(__FreeBSD__)
 return accept4(listener,NULL,NULL,SOCK_CLOEXEC);
#else
 return accept(listener,NULL,NULL);
#endif
}

static int64_t qq_tcp_accept(uint64_t fd) {
 if(fd>INT32_MAX)return -1;
 qq_signal_accept_gate_node *gate=NULL;
 int listener=(int)fd,c=-1;
 if(!qq_signal_accept_gate_acquire(listener,&gate))return -1;
 int flags=fcntl(listener,F_GETFL,0);
 if(flags<0)goto release;
 int blocking=!(flags&O_NONBLOCK);
 if(blocking){
  // Change only the mode bit shared by listener aliases.
  int mode=1;
  if(ioctl(listener,FIONBIO,&mode)<0)goto release;
  int sf=qq_signal_wait_fd();
  struct pollfd p[2]={{listener,POLLIN,0},{sf,POLLIN,0}};
  for(;;){
   if(atomic_load_explicit(&qq_signal_pending,memory_order_relaxed))break;
   int rc=poll(p,sf>=0?2:1,-1);
   if(rc<0){if(errno==EINTR)continue;break;}
   if(sf>=0&&p[1].revents)break;
   if(!p[0].revents)continue;
   c=qq_signal_accept_one(listener);
   if(c>=0||(errno!=EINTR&&errno!=EAGAIN&&errno!=EWOULDBLOCK))break;
  }
 }else{
  do{c=qq_signal_accept_one(listener);}while(c<0&&errno==EINTR);
 }
#if !defined(__linux__) && !defined(__FreeBSD__)
 c=qq_accept_flags(c);
#endif
 if(blocking){
  int mode=0;
  if(ioctl(listener,FIONBIO,&mode)<0){if(c>=0)close(c);c=-1;}
 }
release:
 if(!qq_signal_accept_gate_release(gate)){if(c>=0)close(c);return -1;}
 if(c>=0)qq_nosigpipe(c);
 return (int64_t)c;
}
#endif
