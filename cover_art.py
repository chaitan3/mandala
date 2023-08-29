# Import necessary modules
import requests, sqlite3, os, base64

# Vars
user = ''
dbpath = ''
dim = ''
auth = ''
covpath = ''

# Main function
def main():
    global user, dbpath, dim, auth, covpath
    user = GetUser()
    dbpath = os.path.expanduser("~/.local/share/lutris/pga.db")
    dim = "460x215"
    covpath = os.path.expanduser("~/.cache/lutris/banners/")
    dim = "600x900"
    covpath = os.path.expanduser("~/.cache/lutris/coverart/")
    auth = GetAPIKey()
    co = DBConnect()
    GetGamesList(co)

####### FUNCTIONS


def GetUser():
    try:
        return os.getlogin()
    except:
        print("Could not get session username")
        exit(1)

def GetCoverType():
    global covpath
    questions = [
    inquirer.List('type',
                    message="Would you like to download Steam banners or Steam vertical covers?",
                    choices=['Banner (460x215)', 'Vertical (600x900)'],
                ),
    ]
    ans = inquirer.prompt(questions)["type"]
    print('Cover type set to ' + ans + '\n')
    if ans == 'Banner (460x215)':
        covpath = '/home/' + user + '/.cache/lutris/banners/'
        dim = '460x215'
    else:
        covpath = '/home/' + user + '/.cache/lutris/coverart/'
        dim = '600x900'
    return dim

def SaveAPIKey(key):
    with open('./apikey.txt', 'w') as f:
        f.write(key)

def GetAPIKey():
    if os.path.isfile('./apikey.txt'):
        with open('./apikey.txt', 'r') as f:
            key = f.read().rstrip('\n')
            auth = {'Authorization': 'Bearer ' + key}
            return auth
    else:
        return ''

def SetAPIKey():
    print("Could not find API key")
    print('You need a SteamGriDB API key to use this script.')
    print('You can get one by using your Steam account and heading here: https://www.steamgriddb.com/profile/preferences/api\n')
    api = input("Enter your SteamGridDB API key: ")
    auth = {'Authorization': 'Bearer ' + api}
    TestAPI(auth, api)

def TestAPI(key, api):
    r = requests.get('https://www.steamgriddb.com/api/v2/grids/game/1?dimensions=600x900', headers=key)
    if r.status_code == 200:
        print("API key is valid, saving...")
        SaveAPIKey(api)
    else:
        print("API key is invalid")
        exit(1)

def DBConnect():
    try:
        conn = sqlite3.connect(dbpath)
    except:
        print("Could not find Lutris database 'pga.db'. You can manually edit script's path if necessary")
        exit(1)
    return conn

# Search for a game by name via Lutris database, then get the grid data
def SearchGame(game):
    res = requests.get('https://www.steamgriddb.com/api/v2/search/autocomplete/' + game, headers=auth).json()
    if len(res["data"]) == 0:
        print("Could not find a cover for game " + game)
    else:
        print("Found game " + game.replace('-', ' ').title())
        id = res["data"][0]["id"]
        return id

# Download cover by searching for the game via its name, then via its SteamGriDB's ID
def DownloadCover(name):
    print("Downloading cover for " + name.replace('-', ' ').title())
    gameid = SearchGame(name)
    grids = requests.get('https://www.steamgriddb.com/api/v2/grids/game/' + str(gameid) + '?dimensions=' + dim, headers=auth).json()
    try:
        url = grids["data"][0]["url"]
    except:
        print("Could not find a cover for game " + name)
        return
    r = requests.get(url)
    with open(covpath + name + '.jpg', 'wb') as f:
        f.write(r.content)

# Get all games and for each game, check if it already has a cover
def GetGamesList(co):
    c = co.execute('SELECT slug FROM games')
    games = c.fetchall()
    for entry in games:
        title = entry[0]
        if not os.path.isfile(covpath + title + '.jpg'):
            # If not, download it
            DownloadCover(title)
        else:
            print("Cover for " + title.replace('-', ' ').title() + " already exists")

if __name__ == '__main__':
    main()
