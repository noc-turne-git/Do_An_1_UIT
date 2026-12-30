"""Read-only smoke check for the four locally deployed Vietnam routing graphs."""
import json
from urllib.request import urlopen


def main():
    # Mỹ Khê -> Hội An: matches the route used by VN-06, within the Vietnam extract.
    coordinates = '108.246000,16.062100;108.333000,15.883300'
    for mode, port in [('car', 5000), ('motorbike', 5003), ('walking', 5001), ('bicycle', 5002)]:
        url = (f'http://127.0.0.1:{port}/route/v1/driving/{coordinates}'
               '?overview=full&geometries=geojson&steps=false')
        with urlopen(url, timeout=60) as response:
            body = json.load(response)
            cors = response.headers.get('Access-Control-Allow-Origin')
        if body.get('code') != 'Ok' or not body.get('routes'):
            raise RuntimeError(f'{mode}: routing server returned {body.get("code")}')
        route = body['routes'][0]
        geometry = route.get('geometry', {}).get('coordinates', [])
        if route['distance'] <= 0 or route['duration'] <= 0 or len(geometry) < 2:
            raise RuntimeError(f'{mode}: missing route numbers or geometry')
        print(json.dumps({'mode': mode, 'port': port, 'distance_m': route['distance'],
                          'duration_seconds': route['duration'], 'geometry_points': len(geometry),
                          'weight_name': route.get('weight_name'), 'cors': cors}))


if __name__ == '__main__':
    main()
