//! C11 runtime for single-component filesystem calls and Windows file identities.
pub(super) const C11_FS_AT: &str = r#"#if defined(__linux__) || defined(__APPLE__)
#include <sys/file.h>
#endif
static uint64_t qq_fs_at(uint64_t f,uint64_t op,uint64_t pp,uint64_t n,uint64_t qp,uint64_t qn){
 const char *p=(const char*)(uintptr_t)pp,*q=(const char*)(uintptr_t)qp;
 if(op==0x100)return f==UINT64_MAX&&!n&&!qn?qq_process_abi():-2;
#ifdef _WIN32
 if(!op)return 2;
 (void)q;
 return (uint64_t)qq_win_fs_at(f,op,p,n,qn);
#elif defined(__linux__) || defined(__APPLE__)
 if(!op)return 0;
 unsigned a=op&255;
 uint64_t aux=op>>8;
 if(a==15){
  if(n||qn||f>INT32_MAX||aux<1||aux>5)return -2;
  int lk=aux==1?LOCK_SH:aux==2?LOCK_EX:aux==3?(LOCK_SH|LOCK_NB):aux==4?(LOCK_EX|LOCK_NB):LOCK_UN;
  int r;do{r=flock((int)f,lk);}while(r<0&&errno==EINTR);
  return r==0?0:((aux==3||aux==4)&&(errno==EWOULDBLOCK||errno==EAGAIN)?1:-2);
 }
 if(a==14){
  if(n||qn||aux>0777)return -2;
  if(f==UINT64_MAX)return aux?-2:0;
  return f<=INT32_MAX&&fchmod((int)f,(mode_t)aux)==0?0:-2;
 }
#if defined(O_NOFOLLOW_ANY) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__) && defined(__clang__)
 if(op==21){
  char path[1024];
  if(f!=UINT64_MAX||qn||!n||n>=sizeof path||memchr(p,0,n))return -2;
  memcpy(path,p,n);path[n]=0;
  if(__builtin_available(macOS 11.0,*))return open(path,O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW_ANY);
  return -2;
 }
#endif
 if(a==17){
  struct stat x,y;
  if(n||qn||f>INT32_MAX||aux>INT32_MAX||fstat((int)f,&x)||fstat((int)aux,&y))return -2;
  return S_ISREG(x.st_mode)&&S_ISREG(y.st_mode)&&x.st_dev==y.st_dev&&x.st_ino==y.st_ino;
 }
 if(!a||(a>12&&a!=16)||(f!=UINT64_MAX&&f>INT32_MAX)||aux>INT32_MAX)return -2;
 if((aux&&a!=6&&a!=8&&a!=9)||(a==9&&aux>07777)||(a!=6&&qn))return -2;
 int d=f==UINT64_MAX?AT_FDCWD:(int)f;
 struct stat st;
 if(a==10||a==16){
  if(n||d<0||fstat(d,&st))return -2;
  if(a==16)return S_ISREG(st.st_mode)?(uint64_t)st.st_nlink:(uint64_t)-2;
  return S_ISDIR(st.st_mode)&&st.st_uid==geteuid()&&(st.st_mode&07777)==0700;
 }
 if(!n||n>255||memchr(p,0,n)||(a!=1&&n==2&&!memcmp(p,"..",2)))return -2;
 if(memchr(p,'/',n)&&!(a==1&&d==AT_FDCWD&&n==1))return -2;
 char s[256],t[256];
 memcpy(s,p,n);s[n]=0;
 if(a==6){
  if(!qn||qn>255||memchr(q,0,qn)||memchr(q,'/',qn)||(qn==2&&!memcmp(q,"..",2)))return -2;
  memcpy(t,q,qn);t[qn]=0;
  return renameat(d,s,(int)aux,t)==0?0:-2;
 }
 if(a==3)return mkdirat(d,s,0700)==0?0:-2;
 if(a==4||a==5)return unlinkat(d,s,a==5?AT_REMOVEDIR:0)==0?0:-2;
 if(a==7){
  if(fstatat(d,s,&st,AT_SYMLINK_NOFOLLOW))return errno==ENOENT?-1:-2;
  return S_ISREG(st.st_mode)?1:S_ISDIR(st.st_mode)?2:S_ISLNK(st.st_mode)?3:0;
 }
 if(a==8){
  struct stat z;
  if(fstat(d,&st)||fstatat((int)aux,s,&z,AT_SYMLINK_NOFOLLOW))return -2;
  return st.st_dev==z.st_dev&&st.st_ino==z.st_ino;
 }
 int fl=O_NOFOLLOW|O_CLOEXEC;
 if(a==1||a==11||a==12)fl|=O_DIRECTORY;
#ifdef __linux__
 if(a==1)fl|=0x200000; /* O_PATH */
#endif
 if(a==2)fl|=O_NONBLOCK|O_NOCTTY;
 if(a==9)fl|=O_WRONLY|O_CREAT|O_EXCL;
 int x=openat(d,s,fl,(mode_t)aux);
 if(x<0)return a==1&&errno==ENOENT?-1:-2;
 if(a==2&&(fstat(x,&st)||!S_ISREG(st.st_mode))){close(x);return -2;}
 if(a==12&&(fstat(x,&st)||!S_ISDIR(st.st_mode))){close(x);return -2;}
 if(a==11){
  int ok=!fstat(x,&st)&&S_ISDIR(st.st_mode)&&st.st_uid==geteuid()&&!fchmod(x,0700);
  return !close(x)&&ok?0:-2;
 }
 return x;
#else
 return -2;
#endif
}
"#;
