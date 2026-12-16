"""Words that sound exactly the same, so a transcript cannot show which one was said.

Each pair has the same first-listed pronunciation in CMUdict (American) and a shared one in Britfone (British), or was
checked by hand where one dictionary lacks a word. Left out on purpose: anything that sounds like a number or a
negation ("for"/"four", "no"/"know", "not"/"knot"), pairs that are only similar ("were"/"where", "then"/"than"), and words
with two pronunciations ("read"/"red", "lead"/"led"), because the narrator can really say those wrong.

Pairs are not transitive. ARTICLE_JOINS lists words that sound like "a" and another word: "alone/loan" stands for
"alone" and "a loan".
"""

PAIRS = frozenset("""
abel/able acknowledgement/acknowledgment ad/add adds/ads adviser/advisor aid/aide air/heir airs/heirs aisle/isle
allowed/aloud altar/alter apologised/apologized arc/ark armor/armour ascent/assent aught/ought ax/axe aye/eye
band/banned bare/bear barnes/barns baron/barren based/baste be/bee beach/beech behavior/behaviour bell/belle
bern/burn berry/bury berth/birth bite/byte bites/bytes blessed/blest blew/blue bloc/block boar/bore board/bored
born/borne brake/break brakes/breaks breaches/breeches bread/bred bridal/bridle brows/browse but/butt buy/by buy/bye
by/bye cache/cash cannon/canon canvas/canvass cast/caste catalog/catalogue cede/seed ceiling/sealing cell/sell
cellar/seller cellars/sellers cells/sells cent/scent cent/sent center/centre centers/centres cents/scents
cereal/serial chased/chaste check/cheque check/czech checks/cheques chile/chilly chord/cord chute/shoot cite/sight
cite/site clause/claws coal/cole coarse/course coax/cokes cocks/cox colonel/kernel color/colour colored/coloured
colors/colours complement/compliment core/corps council/counsel councillor/counsellor councils/counsels creak/creek
cream/creme crews/cruise cruise/cruz currant/current daemon/demon days/daze dear/deer defence/defense dew/due
dews/dues dialog/dialogue die/dye died/dyed dies/dyes disc/disk doc/dock docks/docs done/dun doug/dug draft/draught
drafts/draughts dyeing/dying earn/urn eaten/eton eave/eve enquiry/inquiry ewe/you fain/feign faint/feint fair/fare
fate/fete favor/favour favorite/favourite favors/favours feat/feet fill/phil find/fined finish/finnish fir/fur
flair/flare flea/flee flew/flu flour/flower forego/forgo foul/fowl gail/gale gait/gate gays/gaze genes/jeans
gilt/guilt gnu/knew gnu/new grand/grande grate/great gray/grey grease/greece groan/grown guessed/guest guise/guys
hail/hale hair/hare hairs/hares hall/haul harbor/harbour hart/heart hay/hey hayes/haze heal/heel hear/here
heard/herd hew/hue hi/high higher/hire him/hymn hoard/horde hoarse/horse hole/whole holmes/homes holy/wholly
honor/honour honorable/honourable hour/our hours/ours hue/hugh hues/hughes humor/humour idle/idol in/inn inc/ink
inns/ins judgement/judgment judgements/judgments key/quay knead/need kneel/neil knew/new knight/night knights/nights
knit/nit knows/nose labor/labour lain/lane lam/lamb leak/leek leased/least lessen/lesson licence/license lieu/loo
lieu/lou links/lynx lo/low loan/lone loch/lock madam/madame made/maid mae/may mail/male mails/males main/maine
main/mane maine/mane maize/maze manner/manor marc/mark marks/marx marshal/marshall marshal/martial
marvellous/marvelous mat/matt mean/mien meat/meet medal/meddle might/mite mil/mill mind/mined miner/minor
missed/mist moan/mown mode/mowed mold/mould morn/mourn morning/mourning muscle/mussel naval/navel neighbor/neighbour
neighborhood/neighbourhood neighbors/neighbours oar/or oar/ore ode/owed odor/odour or/ore paced/paste packed/pact
pail/pale pain/pane pains/panes pair/pare pair/pear palate/pallet pare/pear parlor/parlour passed/past
patience/patients pause/paws peace/piece peak/peek peal/peel pearl/perl peas/pees pedal/peddle peer/pier peers/piers
per/purr pic/pick plain/plane plains/planes plait/plate pole/poll poles/polls pool/poole populace/populous pore/pour
practice/practise pray/prey principal/principle profit/prophet profits/prophets program/programme pros/prose
rain/reign rain/rein rained/reigned rains/reigns rains/reins raise/rays raise/raze rap/wrap rapped/rapt
rapped/wrapped rapt/wrapped ray/re rays/raze real/reel realise/realize realised/realized recognise/recognize
recognised/recognized reign/rein reigns/reins rhode/road rhode/rode rhodes/roads right/rite right/wright right/write
rights/rites rights/writes ring/wring ringing/wringing rite/wright rite/write rites/writes road/rode roam/rome
role/roll roles/rolls root/route roots/routes rose/rows rosie/rosy rote/wrote rumor/rumour rumors/rumours rung/wrung
rye/wry sail/sale sails/sales scene/seen scent/sent sea/see seam/seem seas/sees seas/seize seek/sikh sees/seize
sew/so sewn/sown shear/sheer shoe/shoo sic/sick side/sighed sighs/size sight/site sights/sites sink/sync slay/sleigh
soar/sore socks/sox sole/soul soles/souls some/sum son/sun sons/suns spec/speck specks/specs staid/stayed
stair/stare stake/steak stationary/stationery steal/steel stile/style storey/story straight/strait suite/sweet
suites/sweets tail/tale tailor/taylor tails/tales taught/taut tea/tee team/teem teas/tease tease/tees tenner/tenor
thai/tie theater/theatre theaters/theatres their/there their/they're there/they're threw/through threw/thru
throes/throws throne/thrown through/thru tide/tied til/till toe/tow tonnes/tons tracked/tract traveler/traveller
travelers/travellers traveling/travelling vain/vane vain/vein vale/veil vane/vein wail/whale waist/waste wait/weight
waited/weighted waits/weights waive/wave wane/wayne war/wore ware/wear ware/where warn/worn way/weigh way/whey
ways/weighs we/wee weak/week weakly/weekly wear/where weather/whether weigh/whey weil/while wet/whet which/witch
whine/wine whit/wit white/wight who's/whose whoa/woe wies/wise wood/would wright/write yew/you yoke/yolk you're/your
""".split())

ARTICLE_JOINS = frozenset("""
abate/bait aboard/bored accompany/company accord/chord accord/cord account/count accounting/counting accounts/counts
acquire/choir acquit/quit addressed/dressed addressing/dressing adore/door affair/fair affair/fare affirm/firm
alas/lass allay/lay allied/lied allowed/loud alone/loan anew/knew apparent/parent appeal/peal appear/peer
appears/peers appoint/point appointed/pointed approve/prove approved/proved aside/sighed assault/salt assign/sign
assigned/signed assigns/signs assure/sure attack/tack attacked/tact attacks/tax attempt/tempt attempted/tempted
attempting/tempting attend/tend attended/tended attends/tends attention/tension attract/tracked attract/tract
attracts/tracts avail/vale avail/veil await/weight awaits/weights aware/wear aware/where away/weigh oblique/bleak
oppose/pose
""".split())
