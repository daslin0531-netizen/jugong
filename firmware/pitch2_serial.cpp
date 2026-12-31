// Pitch2 v5 · serial parameter excerpt for review, not a standalone firmware.
// Only P2Q/P2K and their stopped-state checks are included. Other protocol
// branches are deliberately absent. CAN feedback, PID, IRQ, ring buffer,
// watchdog and RT-Thread declarations must come from the original board.
// An independent second P2Q is initiated by app/ram.py after the write ACK.
static bool p2KpValueOk(unsigned kp)
{
    return kp == 5U || kp == 9U || kp == 10U || kp == 15U || kp == 20U;
}

static bool p2KpAllowed(fp32 kp)
{
    return (kp == 5.0f) || (kp == 9.0f) || (kp == 10.0f) ||
           (kp == 15.0f) || (kp == 20.0f);
}

// P2_RAM_BEGIN. This block changes only the inactive-output speed PID in RAM.
extern bool ju_p2_diag_snapshot_locked(uint32_t now, uint32_t &rx, int16_t &speed);
static volatile bool p2Quiet, p2TicketLive;
static volatile uint32_t p2WatchAt, p2QuietSince, p2IssuedAt;
static volatile uint16_t p2QuietAngle;
static uint32_t p2Ticket, p2WrittenAt;
static uint16_t p2Version, p2IssuedVersion;
static bool p2Written;

// No serial command sets a target, turns an output on or selects a mode.
static bool p2AtRest(uint32_t now, const dji_t &fb)
{
    return p2_inited && pitch2.state && fb.degree_<8192U &&
           (uint32_t)(now-fb.time)<100U && fb.speed_==0 &&
           Ctrl_command.online==0 && ctlr.control==NULL_OK &&
           (uint32_t)(now-dr16_last_tick)>RC_TIMEOUT_TICK &&
           juSwitch==JU_OFF && (juPhase==JU_LOCK || juPhase==JU_IDLE) &&
           (uint32_t)(now-juHeartbeat)<=50U &&
           p2m_state==P2M_IDLE && !p2m_abort_req &&
           p2_v_tgt_cmd==0.0f && p2_ramp.out==0.0f;
}

// Guard against creeping even when the integer speed stays at zero.
static bool p2NearStart(uint16_t angle)
{
    unsigned d=((unsigned)angle-(unsigned)p2QuietAngle)&8191U;
    return d<=3U || d>=8189U;
}

// Called solely at the end of the original 2 ms hard timer. A gap or any
// unsafe observation invalidates a pending ticket, even after conditions recover.
static void p2Watch(uint32_t now,const dji_t &fb)
{
    bool ok=p2AtRest(now,fb);
    if (!ok || !p2Quiet || (uint32_t)(now-p2WatchAt)>10U || !p2NearStart(fb.degree_)) {
        p2TicketLive=false;
        p2QuietSince=now;
        p2QuietAngle=fb.degree_;
        p2Quiet=ok;
    }
    p2WatchAt=now;
    if ((uint32_t)(now-p2IssuedAt)>=1500U) p2TicketLive=false;
}

// Caller holds the IRQ lock. Re-read the latest validated 0x206 sample,
// not just the latched DJI state, and confirm timer continuity and PID identity.
static bool p2CanCommit(uint32_t now)
{
    uint32_t rx;
    int16_t speed;
    const dji_t fb=pitch2.get_data();
    return !juFault && p2Quiet && (uint32_t)(now-p2WatchAt)<=10U &&
           (uint32_t)(now-p2QuietSince)>=500U && p2AtRest(now,fb) && p2NearStart(fb.degree_) &&
           ju_p2_diag_snapshot_locked(now,rx,speed) && rx==fb.time && speed==0 &&
           (!p2Written || (uint32_t)(now-p2WrittenAt)>=1000U);
}

static const char p2Hex[]="0123456789ABCDEF";
static uint8_t p2Crc(const char *p,unsigned n)
{
    uint8_t crc=0;
    for(unsigned i=0;i<n;i++) {
        crc^=(uint8_t)p[i];
        for(unsigned bit=0;bit<8;bit++) crc=(uint8_t)((crc<<1)^((crc&128)?7:0));
    }
    return crc;
}
static bool p2ParseHex(const char *s,uint32_t &out)
{
    out=0;
    for(unsigned i=0;i<8;i++){
        char c=s[i];
        unsigned digit;
        if(c>='0' && c<='9') digit=(unsigned)(c-'0');
        else if(c>='A' && c<='F') digit=(unsigned)(c-'A')+10U;
        else return false;
        out=(out<<4)|digit;
    }
    return true;
}
static void p2Reply(uint32_t req,uint32_t ticket,unsigned ver,unsigned kp,const char *status)
{
    char rid[9]={0}, tid[9]={0}, payload[56];
    for(unsigned i=0;i<8;i++){
        rid[7-i]=p2Hex[req&15U]; req>>=4;
        tid[7-i]=p2Hex[ticket&15U]; ticket>>=4;
    }
    int n=rt_snprintf(payload,sizeof(payload),"P2R,%s,%s,%u,%u,16,0,1,%s",rid,tid,ver,kp,status);
    if(n<=0 || (unsigned)n>=sizeof(payload))return;
    uint8_t crc=p2Crc(payload,(unsigned)n);
    rt_kprintf("#%s*%c%c\n",payload,p2Hex[crc>>4],p2Hex[crc&15]);
}

// P2Q/P2K: stopped RAM tuning (Kp 5/9/10/15/20).
static void juLine(const char *p,unsigned n,uint32_t started)
{
    uint32_t req,provided=0;
    if(n!=15U && n!=27U) {p2TicketLive=false;return;}
    const char cmd=p[2];
    const bool query=(cmd=='Q' && n==15U);
    const bool write=(cmd=='K' && n==27U);
    if((!query && !write) || p[n-3]!='*' || p[0]!='P' || p[1]!='2' ||
       p[3]!=',' || !p2ParseHex(p+4,req)) {
        p2TicketLive=false; return;
    }
    uint8_t crc=p2Crc(p,n-3);
    if(p[n-2]!=p2Hex[crc>>4] || p[n-1]!=p2Hex[crc&15]) {p2TicketLive=false;return;}
    unsigned requested=0;
    if(!query){
        if(p[12]!=',' || p[21]!=',' || !p2ParseHex(p+13,provided)) {p2TicketLive=false;return;}
        if(p[22]>='0' && p[22]<='9' && p[23]>='0' && p[23]<='9')
            requested=(unsigned)(p[22]-'0')*10U+(unsigned)(p[23]-'0');
    }

    rt_base_t irq=rt_hw_interrupt_disable();
    uint32_t now=rt_tick_get();
    bool valid=p2TicketLive && provided!=0 && provided==p2Ticket &&
               p2IssuedVersion==p2Version && (uint32_t)(now-p2IssuedAt)<1500U &&
               (uint32_t)(started-p2IssuedAt)<1500U;
    p2TicketLive=false;  // Successful, denied and replaced requests all consume the previous ticket.
    if(juFault || (uint32_t)(now-started)>=250U){rt_hw_interrupt_enable(irq);return;}
    volatile pid_type_t &pid=p2_pid;
    bool known=p2_inited && pid.mode==PID_POSITION && p2KpAllowed(pid.Kp) &&
               pid.Ki==0.016f && pid.Kd==0.0f;
    bool ready=known && p2CanCommit(now);
    unsigned kp=known?(unsigned)pid.Kp:0U;
    uint32_t ticket=0;
    const char *status;
    if(query){
        status=!known?"WAIT":(ready?"READY":"LOCK");
        if(ready){
            if(!p2Ticket)p2Ticket=now^req;
            if(++p2Ticket==0U)++p2Ticket;
            ticket=p2Ticket;
            p2IssuedAt=now;
            p2IssuedVersion=p2Version;
            p2TicketLive=true;
        }
    } else {
        status="DENY";
        if(valid && ready && p2KpValueOk(requested) && requested!=kp){
            pid_clear(&p2_pid);
            pid.Kp=(fp32)requested;
            kp=(unsigned)pid.Kp;
            ++p2Version;
            p2WrittenAt=now;
            p2Written=true;
            status="OK";
        }
    }
    unsigned version=p2Version;
    rt_hw_interrupt_enable(irq);
    p2Reply(req,ticket,version,kp,status);
}
static void juPoll()
{
    static char buf[27];
    static unsigned n=0;
    static bool active=false,discard=false;
    static uint32_t started=0;
    if(juFault){
        rt_base_t irq=rt_hw_interrupt_disable();
        juOut=juIn;juFault=0;active=discard=p2TicketLive=false;
        rt_hw_interrupt_enable(irq);
        return;
    }
    if(active && (uint32_t)(rt_tick_get()-started)>=250U)active=p2TicketLive=false;
    for(unsigned i=0;i<64 && juIn!=juOut;i++){
        uint8_t at=juOut;
        char ch=(char)juRx[at];
        uint32_t tick=juRxAt[at];
        juOut=(at+1)&127;
        if(ch=='\n'){
            bool accepted=active && !discard;
            active=discard=false;
            if(accepted){juLine(buf,n,started);break;}
        } else if(discard)continue;
        else if(!active && ch=='!'){active=true;n=0;started=tick;}
        else if(active && ch>=32 && ch<=126 && ch!='!' && n<sizeof(buf))buf[n++]=ch;
        else {discard=true;active=p2TicketLive=false;}
    }
}
// P2_RAM_END
