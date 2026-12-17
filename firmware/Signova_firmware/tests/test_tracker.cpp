#include "protocol.h"
#include "stream_tracker.h"
#include <cstdio>
#include <cstdlib>
#define CHECK(c) do{ if(!(c)){ printf("GAGAL baris %d: %s\n", __LINE__, #c); exit(1);} }while(0)
int main(){
  StreamTracker t;
  // 1) urut normal n=2: 0,2,4,6
  for (uint32_t i=0;i<8;i+=2) CHECK(t.onPacket(1,i,2));
  CHECK(t.framesRecv()==8 && t.framesLost()==0 && t.gapEvents()==0 && t.dupLate()==0);
  // 2) gap: paket idx 8 hilang, datang 10
  CHECK(t.onPacket(1,10,2));
  CHECK(t.framesLost()==2 && t.gapEvents()==1 && t.longestGap()==2 && t.framesRecv()==10);
  // 3) duplikat idx 10 dan terlambat idx 8 -> dibuang
  CHECK(!t.onPacket(1,10,2));
  CHECK(!t.onPacket(1,8,2));
  CHECK(t.dupLate()==2 && t.framesRecv()==10 && t.expected()==12);
  // 4) gap lebih panjang: 12 -> 22 (10 frame hilang)
  CHECK(t.onPacket(1,22,2));
  CHECK(t.framesLost()==12 && t.gapEvents()==2 && t.longestGap()==10);
  // 5) stream baru: reset, paket pertama idx 4 berarti 4 frame awal hilang
  CHECK(t.onPacket(2,4,2));
  CHECK(t.streams()==2 && t.streamId()==2 && t.framesLost()==4 && t.framesRecv()==2 && t.dupLate()==0);
  // 6) paket parsial n=1 lalu lanjut
  CHECK(t.onPacket(2,6,1)); CHECK(t.onPacket(2,7,2));
  CHECK(t.framesRecv()==5 && t.framesLost()==4 && t.expected()==9);
  // 7) overlap sebagian (idx 8, n=2 padahal expected 9) -> dibuang sebagai dupLate
  CHECK(!t.onPacket(2,8,2));
  printf("test_tracker: semua kasus lulus\n");
  // ukuran
  printf("sizeof: header=%zu frame=%zu sensorpkt=%zu hb=%zu cmd=%zu ack=%zu\n", sizeof(PktHeader), sizeof(FramePayload), sizeof(SensorPacket), sizeof(HeartbeatPkt), sizeof(CmdPkt), sizeof(AckPkt));
  return 0;
}
